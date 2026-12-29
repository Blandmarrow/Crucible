"""Resumable multi-axis vision attribute batch tagger (M13 Phase 3 PR 2).

Tags images across one or more dataset-scoped `AttributeAxis` definitions using any
Crucible OpenAI-compatible vision LLM provider (Strata, LM Studio, llama.cpp, Ollama,
or billed remote APIs).

Key guarantees:
- **Eligibility:** gated strictly on `provider_sends_images(row)` and
  `vision_verdict(row, model) is True` — never `logprobs_ok` / `caption_check`.
- **Incremental `axes_needed` diffing:** skips axes already covered by a fresh manual
  tag (`pixel_tag` matches `Image.pixel_tag`, unless `overwrite_manual=True`) or a fresh
  model tag (`pixel_tag` and `rubric_hash` match, unless `overwrite_fresh=True`),
  including fresh empty `[]` evaluations on `multi` axes, and packs batches by
  `axes_needed` signature so adding a new axis never re-tags existing ones.
- **Stratified calibration & disagreement matrix:** selects a deterministic calibration
  sample (CLIP farthest-point sampling -> video timeline -> hash/aspect-bucket fallback),
  pauses at `calibration_ready`, records click-to-correct human reviews (also written as
  `source="manual"` tags), and computes per-axis confusion/agreement metrics.
- **Phase 1 batching defaults:** `thinking=off` + prompt-only keyed JSON by default,
  `json_schema` retry on parse/OOV failure, per-cell `1x1` fallback on partial sheet
  failures, `RETRY_CAP_FACTOR=4` on `finish_reason=="length"`, bounded 429 exponential
  backoff with job-local adaptive wave concurrency down to floor `1`, strict OOV value
  rejection, and `paused_budget` / `paused_error` clean pausing.
- **Config key `tag_run_id` (never `run_id`):** keeps automated ComfyUI run hooks and
  `job_retry` cleanly separated.
- **Unified billing:** writes every LLM call to `llm_usage` with `source="batch_job"`
  and `job_id`, keeping interactive chat budgets isolated while honoring daily and
  per-run token caps.

No router imports (`test_router_import_guard.py`).
"""
from __future__ import annotations

import asyncio
from collections import defaultdict
from collections.abc import Sequence
from dataclasses import dataclass
from datetime import datetime, timezone
import hashlib
import logging
import time
from typing import Any
from urllib.parse import urlparse
from uuid import uuid4

import numpy as np
import openai
from fastapi import HTTPException
from pydantic import ValidationError
from sqlalchemy import and_, delete, func, select, update
from sqlalchemy.ext.asyncio import AsyncSession

from backend.config import settings
from backend.ml import openai_compat_captioner, yes_no_logprobs
from backend.ml.chat_stream import cached_tokens, usage_tokens
from backend.models import AnalystPlan, BackgroundJob, Dataset, Image, OpenAIProvider
from backend.models.attributes import (
    AttributeAxis,
    AttributeTagResult,
    AttributeTagRun,
    ImageAttribute,
)
from backend.schemas.image import ImageFilterParams
from backend.schemas.openai_provider import (
    _is_remote,
    provider_is_billed,
    provider_sends_images,
    vision_capped_error,
    vision_entries,
    vision_probe_capped_px,
    vision_verdict,
)
from backend.services import (
    analyst_images,
    attribute_service,
    chat_runner,
    image_filters,
    llm_limiter,
    llm_server,
    vision_batching,
)
from backend.services.threshold_service import get_thresholds
from backend.utils import OUT_OF_TREE_SEND_MSG, chunked, contained_path
from backend.workers.job_queue import job_queue

logger = logging.getLogger(__name__)

JOB_TYPE = "attribute_tag"
RETRY_CAP_FACTOR = vision_batching.RETRY_CAP_FACTOR
VECTOR_BYTES = 768 * 2  # 768 float16 values (CLIP ViT-L/14)

DEFAULT_CALIBRATION_SIZE = 30
MIN_CALIBRATION_SIZE = 1
MAX_CALIBRATION_SIZE = 200
MIN_IMAGE_PX = 128

DEFAULT_MAX_TOKENS_PER_ITEM = 128
MIN_BATCH_OUTPUT_CAP = 256
EST_OUT_TOKENS_PER_AXIS = 12
EST_OUT_TOKENS_OVERHEAD = 20

MAX_429_RETRIES = 4
BACKOFF_BASE_S = 1.0
BACKOFF_MAX_S = 16.0
MAX_CONSECUTIVE_ERRORS = 5
_MAX_FAILED_DETAILS = 50
_LABEL_MAX = 200
_ACTIVE = ("pending", "running")
_PIXEL_TAG_META_KEY = "_pixel_tag"

# In-process guard preventing concurrent `resume_run` / `retry_job` calls on the same
# `AttributeTagRun` from both passing `_in_flight` across awaits and double-billing.
_resuming_runs: set[str] = set()

_ALLOWED_SCOPE_FILTER_KEYS = frozenset(ImageFilterParams.model_fields) - {"dataset_id"}


def _now() -> datetime:
    return datetime.now(timezone.utc).replace(tzinfo=None)


def _public_attr_map(data: dict[str, Any] | None) -> dict[str, Any] | None:
    """Return a copy of a `predicted` or `human_corrected` JSON map with internal
    `_`-prefixed metadata keys (such as `_pixel_tag`) stripped."""
    if data is None:
        return None
    if not isinstance(data, dict):
        return None
    return {k: v for k, v in data.items() if not str(k).startswith("_")}


# ── Eligibility & provider options ─────────────────────────────────────────────


def eligibility_error(row: OpenAIProvider, model: str) -> str | None:
    """Why this provider/model cannot run attribute tagging, or None.

    Gated strictly on `send_images` + `vision_verdict` — never `logprobs_ok`.
    """
    if not provider_sends_images(row):
        return (
            "This provider is not set to receive images. Turn on Send images for it in "
            "Settings → LLM Providers."
        )
    verdict = vision_verdict(row, model)
    if verdict is None:
        return (
            f"{model} has not passed Crucible's vision check on this provider. "
            "Run Check vision for it in Settings → LLM Providers."
        )
    if verdict is False:
        return (
            f"{model} failed Crucible's vision check on this provider. "
            "Choose a model that passed Check vision."
        )
    capped = vision_probe_capped_px(row, model)
    if capped is not None:
        return vision_capped_error(model, capped[0], capped[1])
    return None


async def check_eligible(db: AsyncSession, provider_id: str, model: str) -> OpenAIProvider:
    """Return the provider row or raise HTTPException (404/422/409)."""
    row = await db.get(OpenAIProvider, provider_id)
    if row is None:
        raise HTTPException(404, "Provider not found")
    clean_model = (model or "").strip()
    if not clean_model:
        raise HTTPException(422, "Choose a model to tag with.")
    error = eligibility_error(row, clean_model)
    if error:
        raise HTTPException(409, error)
    return row


async def tag_options(db: AsyncSession) -> dict[str, Any]:
    """Providers and vision-checked models eligible for attribute batch tagging."""
    from backend.services.caption_setup import provider_warning

    rows = (await db.execute(select(OpenAIProvider).order_by(OpenAIProvider.name))).scalars().all()
    providers: list[dict[str, Any]] = []
    images_off = 0
    for row in rows:
        if not provider_sends_images(row):
            images_off += 1
            continue
        host = urlparse(row.base_url).hostname or row.base_url
        remote = _is_remote(row.base_url)
        billed = provider_is_billed(row)
        models: list[dict[str, Any]] = []
        for m, entry in vision_entries(row).items():
            capped = vision_probe_capped_px(row, m)
            models.append({
                "model": m,
                "ok": entry.ok and capped is None,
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
        models.sort(key=lambda item: (not item["ok"], item["model"].lower()))
        providers.append({
            "id": row.id,
            "name": row.name,
            "host": host,
            "default_model": row.default_model or "",
            "is_remote": remote,
            "is_billed": billed,
            "max_image_px": int(row.max_image_px or analyst_images.DEFAULT_IMAGE_PX),
            "max_concurrent": int(row.max_concurrent or 1),
            "warning": provider_warning(remote, billed, host),
            "models": models,
        })
    return {"providers": providers, "images_off": images_off}


# ── Scope validation, axes & incremental diffing ───────────────────────────────


async def _require_dataset(db: AsyncSession, dataset_id: str) -> Dataset:
    ds = await db.get(Dataset, dataset_id)
    if ds is None:
        raise HTTPException(404, "Dataset not found")
    return ds


async def _resolve_axes(
    db: AsyncSession,
    dataset_id: str,
    axis_ids: Sequence[str] | None,
) -> list[AttributeAxis]:
    axes = await attribute_service.list_axes(db, dataset_id)
    if not axes:
        raise HTTPException(400, "Define at least one attribute axis on this dataset first.")
    if axis_ids is None:
        return axes
    wanted = list(dict.fromkeys(axis_ids))
    if not wanted:
        raise HTTPException(400, "Select at least one attribute axis to tag.")
    by_id = {a.id: a for a in axes}
    missing = [aid for aid in wanted if aid not in by_id]
    if missing:
        raise HTTPException(404, f"Unknown attribute axis id(s): {', '.join(missing[:5])}")
    return [by_id[aid] for aid in wanted]


def _snapshot_axes(axes: Sequence[AttributeAxis]) -> list[dict[str, Any]]:
    return [
        {
            "id": a.id,
            "key": a.key,
            "display_name": a.display_name,
            "kind": a.kind,
            "allowed_values": [dict(v) for v in (a.allowed_values or [])],
            "rubric": a.rubric or "",
            "rubric_hash": a.rubric_hash or "",
        }
        for a in axes
    ]


def validate_scope_args(
    dataset_id: str,
    *,
    image_ids: Sequence[str] | None = None,
    scope_spec: dict[str, Any] | None = None,
) -> tuple[list[str] | None, dict[str, Any] | None]:
    """Validate and canonicalize `(image_ids, scope_spec)` so invalid inputs fail with
    HTTP 400/422 instead of raising 500 or silently widening to the entire dataset."""
    if image_ids is not None and scope_spec is not None:
        raise HTTPException(400, "Provide either image_ids or scope_spec, not both.")

    if image_ids is not None:
        if not isinstance(image_ids, (list, tuple)) or any(not isinstance(i, str) for i in image_ids):
            raise HTTPException(400, "image_ids must be a list of image ID strings.")
        if len(image_ids) > image_filters.SELECT_ALL_ID_CAP:
            raise HTTPException(
                422, f"At most {image_filters.SELECT_ALL_ID_CAP} image_ids per request"
            )
        deduped = list(dict.fromkeys(image_ids))
        return deduped, {"image_ids": deduped}

    if scope_spec is None:
        return None, None

    if not isinstance(scope_spec, dict):
        raise HTTPException(400, "scope_spec must be a JSON object.")

    if "image_ids" in scope_spec:
        extra = set(scope_spec) - {"image_ids"}
        if extra:
            raise HTTPException(
                400, f"scope_spec with image_ids cannot include other keys: {', '.join(sorted(extra))}"
            )
        raw_ids = scope_spec["image_ids"]
        if not isinstance(raw_ids, list) or any(not isinstance(i, str) for i in raw_ids):
            raise HTTPException(400, "scope_spec.image_ids must be a list of image ID strings.")
        if len(raw_ids) > image_filters.SELECT_ALL_ID_CAP:
            raise HTTPException(
                422, f"At most {image_filters.SELECT_ALL_ID_CAP} image_ids per request"
            )
        deduped = list(dict.fromkeys(raw_ids))
        return deduped, {"image_ids": deduped}

    unknown = sorted(set(scope_spec) - _ALLOWED_SCOPE_FILTER_KEYS)
    if unknown:
        raise HTTPException(
            400, f"Unknown scope_spec filter key(s): {', '.join(unknown[:5])}"
        )

    if not scope_spec:
        return None, None

    try:
        ImageFilterParams(dataset_id=dataset_id, **scope_spec)
    except ValidationError as exc:
        msg = "; ".join(f"{'.'.join(map(str, e.get('loc', ())))}: {e.get('msg', '')}" for e in exc.errors()[:3])
        raise HTTPException(400, f"Invalid scope_spec: {msg}") from exc
    return None, dict(scope_spec)


async def _resolve_scope_rows(
    db: AsyncSession,
    dataset_id: str,
    *,
    image_ids: Sequence[str] | None = None,
    scope_spec: dict[str, Any] | None = None,
    include_clip: bool = False,
) -> list[dict[str, Any]]:
    """Return ordered metadata dicts for every image in scope inside `dataset_id`."""
    resolved_ids, validated_spec = validate_scope_args(
        dataset_id, image_ids=image_ids, scope_spec=scope_spec
    )
    cols = [
        Image.id,
        Image.filename,
        Image.file_path,
        Image.width,
        Image.height,
        Image.pixel_tag,
        Image.subfolder,
        Image.source_video_id,
        Image.source_timestamp_ms,
    ]
    if include_clip:
        cols.append(Image.clip_embedding)

    rows_raw = []
    if resolved_ids is not None:
        if not resolved_ids:
            return []
        by_id: dict[str, Any] = {}
        for chunk in chunked(resolved_ids):
            stmt = select(*cols).where(Image.dataset_id == dataset_id, Image.id.in_(chunk))
            for r in (await db.execute(stmt)).all():
                by_id[r.id] = r
        rows_raw = [by_id[iid] for iid in resolved_ids if iid in by_id]
    elif validated_spec:
        params = ImageFilterParams(dataset_id=dataset_id, **validated_spec)
        stmt = image_filters._apply_image_filters(select(*cols), params).order_by(Image.id)
        rows_raw = list((await db.execute(stmt)).all())
    else:
        stmt = select(*cols).where(Image.dataset_id == dataset_id).order_by(Image.id)
        rows_raw = list((await db.execute(stmt)).all())

    out: list[dict[str, Any]] = []
    for r in rows_raw:
        item = {
            "id": r.id,
            "filename": r.filename,
            "file_path": r.file_path,
            "width": r.width,
            "height": r.height,
            "pixel_tag": r.pixel_tag,
            "subfolder": r.subfolder or "",
            "source_video_id": r.source_video_id,
            "source_timestamp_ms": r.source_timestamp_ms,
        }
        if include_clip:
            item["clip_embedding"] = r.clip_embedding
        out.append(item)
    return out


async def _load_fresh_empty_multi_coverage(
    db: AsyncSession,
    dataset_id: str,
    image_ptag_by_id: dict[str, str],
    multi_axes: Sequence[dict[str, Any]],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Return `(fresh_manual_empty, fresh_model_empty)` sets of `(image_id, axis_id)`
    from prior `AttributeTagResult` rows where a `kind == "multi"` axis was explicitly
    evaluated to `[]` on the image's current `pixel_tag` (and matching `rubric_hash` for
    model evaluations). Prevents empty multi-axis results from looking untagged forever."""
    if not image_ptag_by_id or not multi_axes:
        return set(), set()

    axis_by_key = {ax["key"]: ax for ax in multi_axes}
    fresh_manual: set[tuple[str, str]] = set()
    fresh_model: set[tuple[str, str]] = set()

    # Load runs for this dataset to read each run's frozen `rubric_hash` per axis key.
    run_rows = (
        await db.execute(
            select(AttributeTagRun.id, AttributeTagRun.axes_snapshot).where(
                AttributeTagRun.dataset_id == dataset_id
            )
        )
    ).all()
    if not run_rows:
        return fresh_manual, fresh_model

    run_hashes: dict[str, dict[str, str]] = {}
    for rid, snap in run_rows:
        hmap: dict[str, str] = {}
        for ax in (snap or []):
            if isinstance(ax, dict) and ax.get("key"):
                hmap[ax["key"]] = str(ax.get("rubric_hash") or "")
        run_hashes[rid] = hmap

    run_ids = list(run_hashes)
    img_ids = list(image_ptag_by_id)
    for chunk in chunked(img_ids):
        res_rows = (
            await db.execute(
                select(
                    AttributeTagResult.tag_run_id,
                    AttributeTagResult.image_id,
                    AttributeTagResult.status,
                    AttributeTagResult.predicted,
                    AttributeTagResult.human_corrected,
                ).where(
                    AttributeTagResult.tag_run_id.in_(run_ids),
                    AttributeTagResult.image_id.in_(chunk),
                )
            )
        ).all()
        for rid, iid, status, pred, hcorr in res_rows:
            cur_ptag = image_ptag_by_id.get(iid, "")
            if isinstance(hcorr, dict) and _PIXEL_TAG_META_KEY in hcorr:
                if (hcorr.get(_PIXEL_TAG_META_KEY) or "") == cur_ptag:
                    for key, ax in axis_by_key.items():
                        if key in hcorr and hcorr[key] == []:
                            fresh_manual.add((iid, ax["id"]))
            if status == "ok" and isinstance(pred, dict) and _PIXEL_TAG_META_KEY in pred:
                if (pred.get(_PIXEL_TAG_META_KEY) or "") == cur_ptag:
                    r_hmap = run_hashes.get(rid, {})
                    for key, ax in axis_by_key.items():
                        if (
                            key in pred
                            and pred[key] == []
                            and r_hmap.get(key, "") == (ax.get("rubric_hash") or "")
                        ):
                            fresh_model.add((iid, ax["id"]))

    return fresh_manual, fresh_model


async def compute_axes_needed(
    db: AsyncSession,
    image_rows: Sequence[dict[str, Any]],
    axes_snapshot: Sequence[dict[str, Any]],
    *,
    dataset_id: str | None = None,
    overwrite_manual: bool = False,
    overwrite_fresh: bool = False,
) -> dict[str, list[dict[str, Any]]]:
    """Return `{image_id: [axis_snap, ...]}` listing only the axes each image still needs.

    - Fresh manual rows (`source == 'manual'` and matching `pixel_tag`, plus fresh manual
      empty `[]` evaluations on `multi` axes) are skipped unless `overwrite_manual=True`.
    - Fresh model rows (`source == 'model'`, matching `pixel_tag`, and matching
      `rubric_hash`, plus fresh model empty `[]` evaluations on `multi` axes) are skipped
      unless `overwrite_fresh=True`.
    """
    if not image_rows or not axes_snapshot:
        return {}
    if overwrite_manual and overwrite_fresh:
        all_axes = list(axes_snapshot)
        return {r["id"]: list(all_axes) for r in image_rows}

    axis_ids = [ax["id"] for ax in axes_snapshot]
    img_ids = [r["id"] for r in image_rows]
    image_ptag_by_id = {r["id"]: (r.get("pixel_tag") or "") for r in image_rows}

    # Map `(image_id, axis_id)` -> list of `(source, pixel_tag, rubric_hash)`.
    existing: dict[tuple[str, str], list[tuple[str, str | None, str | None]]] = defaultdict(list)
    for chunk in chunked(img_ids):
        stmt = select(
            ImageAttribute.image_id,
            ImageAttribute.axis_id,
            ImageAttribute.source,
            ImageAttribute.pixel_tag,
            ImageAttribute.rubric_hash,
        ).where(
            ImageAttribute.image_id.in_(chunk),
            ImageAttribute.axis_id.in_(axis_ids),
        )
        for iid, aid, src, ptag, rhash in (await db.execute(stmt)).all():
            existing[(iid, aid)].append((src, ptag, rhash))

    multi_axes = [ax for ax in axes_snapshot if ax.get("kind") == "multi"]
    fresh_manual_empty: set[tuple[str, str]] = set()
    fresh_model_empty: set[tuple[str, str]] = set()
    if dataset_id and multi_axes:
        fresh_manual_empty, fresh_model_empty = await _load_fresh_empty_multi_coverage(
            db, dataset_id, image_ptag_by_id, multi_axes
        )

    needed: dict[str, list[dict[str, Any]]] = {}
    for row in image_rows:
        iid = row["id"]
        img_ptag = image_ptag_by_id[iid]
        ax_list: list[dict[str, Any]] = []
        for ax in axes_snapshot:
            pair = (iid, ax["id"])
            rows_for_pair = existing.get(pair)
            has_any_rows = bool(rows_for_pair)
            has_fresh_manual = (
                (not has_any_rows and pair in fresh_manual_empty)
                or (
                    has_any_rows
                    and any(
                        src == "manual" and (ptag or "") == img_ptag
                        for src, ptag, _ in rows_for_pair
                    )
                )
            )
            if has_fresh_manual and not overwrite_manual:
                continue
            ax_rhash = ax.get("rubric_hash") or ""
            has_fresh_model = (
                (not has_any_rows and pair in fresh_model_empty)
                or (
                    has_any_rows
                    and any(
                        src == "model" and (ptag or "") == img_ptag and (rhash or "") == ax_rhash
                        for src, ptag, rhash in rows_for_pair
                    )
                )
            )
            if has_fresh_model and not overwrite_fresh:
                continue
            ax_list.append(ax)
        if ax_list:
            needed[iid] = ax_list
    return needed


# ── Stratified calibration sampling (CLIP -> video timeline -> hash/aspect) ────


def _decode_clip_vec(blob: bytes | None) -> np.ndarray | None:
    if not blob or len(blob) != VECTOR_BYTES:
        return None
    vec = np.frombuffer(blob, dtype=np.float16).astype(np.float32)
    norm = float(np.linalg.norm(vec))
    return (vec / norm) if norm > 1e-8 else None


def _hash_order_key(seed: str, image_id: str) -> str:
    return hashlib.sha1(f"{seed}:{image_id}".encode("utf-8")).hexdigest()


def _farthest_point_indices(vecs: np.ndarray, k: int, seed: str) -> list[int]:
    n = len(vecs)
    if n == 0 or k <= 0:
        return []
    k = min(k, n)
    first = int(hashlib.sha256(seed.encode("utf-8")).hexdigest()[:8], 16) % n
    picked = [first]
    max_sim = vecs @ vecs[first]
    max_sim[first] = 2.0
    for _ in range(1, k):
        nxt = int(np.argmin(max_sim))
        picked.append(nxt)
        sim = vecs @ vecs[nxt]
        max_sim = np.maximum(max_sim, sim)
        max_sim[nxt] = 2.0
    return picked


def _select_video_timeline(rows: Sequence[dict[str, Any]], k: int, seed: str) -> list[str]:
    by_video: dict[str, list[dict[str, Any]]] = defaultdict(list)
    for r in rows:
        vid = r.get("source_video_id") or ""
        by_video[vid].append(r)

    queues: dict[str, list[str]] = {}
    for vid, grp in sorted(by_video.items()):
        if vid:
            ordered = sorted(
                grp,
                key=lambda r: (
                    r.get("source_timestamp_ms") if r.get("source_timestamp_ms") is not None else -1,
                    r["id"],
                ),
            )
            n = len(ordered)
            if n <= 1:
                queues[vid] = [ordered[0]["id"]]
            else:
                target = min(n, k)
                step = (n - 1) / max(target - 1, 1)
                idxs = list(dict.fromkeys(int(round(i * step)) for i in range(target)))
                queues[vid] = [ordered[i]["id"] for i in idxs]
        else:
            ordered = sorted(grp, key=lambda r: _hash_order_key(seed, r["id"]))
            queues[vid] = [r["id"] for r in ordered]

    keys = [v for v in sorted(queues) if v] + ([""] if "" in queues else [])
    picked: list[str] = []
    pos = {key: 0 for key in keys}
    while len(picked) < k:
        progressed = False
        for key in keys:
            q = queues[key]
            idx = pos[key]
            if idx < len(q):
                picked.append(q[idx])
                pos[key] = idx + 1
                progressed = True
                if len(picked) >= k:
                    break
        if not progressed:
            break
    return picked


def _select_hash_aspect(rows: Sequence[dict[str, Any]], k: int, seed: str) -> list[str]:
    groups: dict[tuple[str, str], list[str]] = defaultdict(list)
    for r in rows:
        b = vision_batching.aspect_bucket(r.get("width"), r.get("height"))
        sub = str(r.get("subfolder") or "")
        groups[(b, sub)].append(r["id"])
    for key in groups:
        groups[key].sort(key=lambda iid: _hash_order_key(seed, iid))
    keys = sorted(groups)
    pos = {key: 0 for key in keys}
    picked: list[str] = []
    while len(picked) < k:
        progressed = False
        for key in keys:
            grp = groups[key]
            idx = pos[key]
            if idx < len(grp):
                picked.append(grp[idx])
                pos[key] = idx + 1
                progressed = True
                if len(picked) >= k:
                    break
        if not progressed:
            break
    return picked


def select_calibration_sample(
    rows: Sequence[dict[str, Any]],
    k: int,
    *,
    seed: str,
) -> tuple[list[str], str]:
    """Deterministically sample up to `k` diverse images for calibration review.

    Strategy cascade:
    1. **CLIP farthest-point sampling** (`clip_fps`) when stored CLIP embeddings are available.
    2. **Video timeline stratification** (`video_timeline`) when images come from source videos.
    3. **Hash + aspect/subfolder stratification** (`hash_aspect`) otherwise.
    """
    ordered = sorted(rows, key=lambda r: r["id"])
    if not ordered or k <= 0:
        return [], "hash_aspect"
    if len(ordered) <= k:
        return [r["id"] for r in ordered], "all"

    embedded_rows: list[dict[str, Any]] = []
    embedded_vecs: list[np.ndarray] = []
    unembedded_rows: list[dict[str, Any]] = []
    for r in ordered:
        v = _decode_clip_vec(r.get("clip_embedding"))
        if v is not None:
            embedded_rows.append(r)
            embedded_vecs.append(v)
        else:
            unembedded_rows.append(r)

    if embedded_vecs and (len(embedded_vecs) >= k or len(embedded_vecs) >= len(ordered) // 2):
        mat = np.stack(embedded_vecs, axis=0)
        take_clip = min(k, len(embedded_rows))
        picked_ids = [embedded_rows[i]["id"] for i in _farthest_point_indices(mat, take_clip, seed)]
        if len(picked_ids) < k and unembedded_rows:
            rem = k - len(picked_ids)
            if any(r.get("source_video_id") for r in unembedded_rows):
                picked_ids.extend(_select_video_timeline(unembedded_rows, rem, seed))
            else:
                picked_ids.extend(_select_hash_aspect(unembedded_rows, rem, seed))
        return picked_ids[:k], "clip_fps"

    if any(r.get("source_video_id") for r in ordered):
        return _select_video_timeline(ordered, k, seed), "video_timeline"

    return _select_hash_aspect(ordered, k, seed), "hash_aspect"


# ── Unified pre-run token / batch / budget estimator ───────────────────────────


def _valid_measured_tok(val: Any) -> int | None:
    if isinstance(val, int) and not isinstance(val, bool):
        if analyst_images.MIN_MEASURED_IMAGE_TOKENS <= val <= analyst_images.MAX_MEASURED_IMAGE_TOKENS:
            return val
    return None


def _provider_image_tokens_at(provider: OpenAIProvider, model: str, px: int) -> int:
    stored = getattr(provider, "vision_probe", None)
    entry = stored.get(model) if isinstance(stored, dict) else None
    if isinstance(entry, dict) and entry.get("ok") is True:
        tok_512 = _valid_measured_tok(entry.get("image_tokens_512"))
        if px <= vision_batching.TWO_POINT_BASE_PX and tok_512 is not None:
            return tok_512
        tok_hi = _valid_measured_tok(entry.get("image_tokens"))
        px_hi = entry.get("max_image_px")
        expected_probe_px = analyst_images.probe_image_px(getattr(provider, "max_image_px", None))
        if (
            tok_hi is not None
            and isinstance(px_hi, int) and not isinstance(px_hi, bool)
            and px_hi == expected_probe_px
            and px == px_hi
        ):
            return tok_hi
    return analyst_images.image_tokens_for_size(provider, model, px, px)


def _pack_by_axes_signature(
    image_rows: Sequence[dict[str, Any]],
    needed_map: dict[str, list[dict[str, Any]]],
    arm: str,
) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
    """Group images by their `axes_needed` signature, then pack each group into batches
    using `vision_batching.pack_batches` (aspect-grouped for contact sheets).

    Images marked `prev_failed=True` are packed in a second tier strictly after all
    untried images so persistent per-image failures cannot block untried images on resume."""
    batch_size, _cols, _rows = vision_batching.arm_geometry(arm)
    group_by_aspect = arm.startswith("sheet_")

    def _pack_tier(
        tier_rows: Sequence[dict[str, Any]],
    ) -> list[tuple[list[dict[str, Any]], list[dict[str, Any]]]]:
        by_sig: dict[tuple[str, ...], tuple[list[dict[str, Any]], list[dict[str, Any]]]] = {}
        for row in tier_rows:
            axes = needed_map.get(row["id"])
            if not axes:
                continue
            sig = tuple(ax["id"] for ax in axes)
            if sig not in by_sig:
                by_sig[sig] = (axes, [])
            by_sig[sig][1].append(row)

        tier_plan: list[tuple[list[dict[str, Any]], list[dict[str, Any]]]] = []
        for sig in sorted(by_sig):
            axes, grp = by_sig[sig]
            for batch in vision_batching.pack_batches(grp, batch_size, group_by_aspect=group_by_aspect):
                tier_plan.append((batch, axes))
        return tier_plan

    untried = [r for r in image_rows if not r.get("prev_failed")]
    prev_failed = [r for r in image_rows if r.get("prev_failed")]
    return _pack_tier(untried) + _pack_tier(prev_failed)


def _parse_config_image_px(cfg: dict[str, Any] | None) -> int | None:
    if not isinstance(cfg, dict):
        return None
    raw = cfg.get("image_px")
    if isinstance(raw, int) and not isinstance(raw, bool) and raw >= MIN_IMAGE_PX:
        return raw
    return None


def _validate_image_px(image_px: int | None) -> int | None:
    if image_px is None:
        return None
    if isinstance(image_px, bool) or not isinstance(image_px, int) or image_px < MIN_IMAGE_PX:
        raise HTTPException(400, f"image_px must be an integer >= {MIN_IMAGE_PX}.")
    return image_px


def resolve_image_sizing(
    provider: OpenAIProvider | None,
    resolved_arm: str,
    image_px: int | None = None,
) -> tuple[int, int, int, int]:
    """Return `(single_px, cell_px, sheet_px, effective_image_px)` clamped to `provider.max_image_px`.

    `1x1` mode, `1x1` per-cell fallback, and 1-image tail batches use `single_px`
    (following `provider.max_image_px` directly unless overridden via `image_px`).
    Multi-image modes retain their defaults (`512` per cell for `4x1`, `1024` sheet
    for `2x2`/`3x3`) unless overridden, always clamped to `provider.max_image_px`.
    """
    prov_max_px = max(
        1,
        int(getattr(provider, "max_image_px", None) or analyst_images.DEFAULT_IMAGE_PX),
    )
    single_px = min(image_px, prov_max_px) if image_px else prov_max_px
    cell_px = min(image_px or vision_batching.DEFAULT_CELL_PX, prov_max_px)
    sheet_px = min(image_px or vision_batching.DEFAULT_SHEET_PX, prov_max_px)
    if resolved_arm == "1x1":
        effective_px = single_px
    elif resolved_arm == "multi_part":
        effective_px = cell_px
    else:
        effective_px = sheet_px
    return single_px, cell_px, sheet_px, effective_px


def _estimate_batches_and_tokens(
    provider: OpenAIProvider,
    clean_model: str,
    resolved_arm: str,
    effective_rows: Sequence[dict[str, Any]],
    needed_map: dict[str, list[dict[str, Any]]],
    *,
    include_uncertain: bool,
    image_px: int | None = None,
) -> tuple[int, int, int]:
    """Return `(estimated_batches, estimated_tokens_in, estimated_tokens_out)`."""
    batches = _pack_by_axes_signature(effective_rows, needed_map, resolved_arm)
    single_px, cell_px, sheet_px, _effective_px = resolve_image_sizing(
        provider, resolved_arm, image_px
    )

    tok_single = _provider_image_tokens_at(provider, clean_model, single_px)
    tok_cell = _provider_image_tokens_at(provider, clean_model, cell_px)
    tok_sheet = _provider_image_tokens_at(provider, clean_model, sheet_px)

    est_in = 0
    est_out = 0
    for batch, ax_subset in batches:
        n_cells = len(batch)
        rubric = vision_batching.rubric_from_axes(ax_subset)
        if resolved_arm == "1x1" or n_cells == 1:
            sys_p, usr_p = vision_batching.build_prompt(
                rubric, None, include_uncertain=include_uncertain, arm="1x1"
            )
            img_toks = tok_single
        elif resolved_arm == "multi_part":
            labels = vision_batching.grid_cell_labels(1, n_cells)
            sys_p, usr_p = vision_batching.build_prompt(
                rubric, labels, include_uncertain=include_uncertain, arm="multi_part"
            )
            img_toks = tok_cell * n_cells
        else:
            _bs, cols, rows = vision_batching.arm_geometry(resolved_arm)
            labels = vision_batching.grid_cell_labels(cols, rows)[:n_cells]
            sys_p, usr_p = vision_batching.build_prompt(
                rubric, labels, include_uncertain=include_uncertain, arm=resolved_arm
            )
            img_toks = tok_sheet
        prompt_toks = chat_runner.estimate_tokens(len(sys_p) + len(usr_p))
        est_in += img_toks + prompt_toks
        est_out += n_cells * (EST_OUT_TOKENS_OVERHEAD + len(ax_subset) * EST_OUT_TOKENS_PER_AXIS)
    return len(batches), est_in, est_out


async def estimate_tag_run(
    db: AsyncSession,
    dataset_id: str,
    *,
    provider_id: str,
    model: str,
    axis_ids: Sequence[str] | None = None,
    batch_mode: str = "auto",
    mode: str = "full",
    calibration_size: int = DEFAULT_CALIBRATION_SIZE,
    overwrite_manual: bool = False,
    overwrite_fresh: bool = False,
    include_uncertain: bool = False,
    image_px: int | None = None,
    max_tokens_budget: int | None = None,
    image_ids: Sequence[str] | None = None,
    scope_spec: dict[str, Any] | None = None,
) -> dict[str, Any]:
    """Unified pre-run estimator for both calibration and full tagging runs."""
    await _require_dataset(db, dataset_id)
    clean_image_px = _validate_image_px(image_px)
    clean_model = (model or "").strip()
    provider = await check_eligible(db, provider_id, clean_model)
    axes = await _resolve_axes(db, dataset_id, axis_ids)
    axes_snap = _snapshot_axes(axes)

    try:
        resolved_arm = vision_batching.resolve_batch_mode(batch_mode, provider, clean_model)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    single_px, cell_px, sheet_px, effective_px = resolve_image_sizing(
        provider, resolved_arm, clean_image_px
    )

    scope_rows = await _resolve_scope_rows(
        db, dataset_id, image_ids=image_ids, scope_spec=scope_spec, include_clip=False
    )
    needed_map = await compute_axes_needed(
        db, scope_rows, axes_snap,
        dataset_id=dataset_id,
        overwrite_manual=overwrite_manual,
        overwrite_fresh=overwrite_fresh,
    )

    total_in_scope = len(scope_rows)
    all_needed_rows = [r for r in scope_rows if r["id"] in needed_map]
    images_already_fresh = total_in_scope - len(all_needed_rows)

    if mode == "calibration":
        cal_k = max(MIN_CALIBRATION_SIZE, min(MAX_CALIBRATION_SIZE, int(calibration_size)))
        effective_rows = all_needed_rows[:cal_k]
    else:
        effective_rows = all_needed_rows

    per_axis_needed: dict[str, int] = {ax["key"]: 0 for ax in axes_snap}
    for r in effective_rows:
        for ax in needed_map[r["id"]]:
            per_axis_needed[ax["key"]] = per_axis_needed.get(ax["key"], 0) + 1

    est_batches, est_in, est_out = _estimate_batches_and_tokens(
        provider,
        clean_model,
        resolved_arm,
        effective_rows,
        needed_map,
        include_uncertain=include_uncertain,
        image_px=clean_image_px,
    )

    est_total = est_in + est_out
    billed = provider_is_billed(provider)
    thresholds = await get_thresholds(db)
    daily_used = await chat_runner.billed_used(db) if billed else 0
    daily_budget = int(thresholds.analyst_daily_budget_tokens)
    daily_remaining = max(0, daily_budget - daily_used) if billed else None

    stored_probe = (provider.vision_probe or {}).get(clean_model) if isinstance(provider.vision_probe, dict) else None
    vision_regime = stored_probe.get("vision_regime") if isinstance(stored_probe, dict) else None
    recommended_batch_mode = stored_probe.get("recommended_batch_mode") if isinstance(stored_probe, dict) else None

    return {
        "dataset_id": dataset_id,
        "provider_id": provider.id,
        "model": clean_model,
        "mode": mode,
        "requested_batch_mode": batch_mode,
        "resolved_batch_mode": resolved_arm,
        "image_px": clean_image_px,
        "effective_image_px": effective_px,
        "single_px": single_px,
        "cell_px": cell_px,
        "sheet_px": sheet_px,
        "vision_regime": vision_regime,
        "recommended_batch_mode": recommended_batch_mode,
        "total_in_scope": total_in_scope,
        "images_to_tag": len(effective_rows),
        "images_already_fresh": images_already_fresh,
        "per_axis_needed": per_axis_needed,
        "estimated_batches": est_batches,
        "estimated_tokens_in": est_in,
        "estimated_tokens_out": est_out,
        "estimated_total_tokens": est_total,
        "billed": billed,
        "daily_used": daily_used,
        "daily_budget": daily_budget,
        "daily_remaining": daily_remaining,
        "exceeds_daily_budget": bool(billed and (daily_used + est_total > daily_budget)),
        "max_tokens_budget": max_tokens_budget,
        "exceeds_run_budget": bool(max_tokens_budget is not None and est_total > max_tokens_budget),
    }


# ── Low-level batch caller (thinking=off, json_schema retry, 429 backoff) ──────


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


class _BatchCaller:
    """Executes structured vision classification calls with Phase 1 locked defaults:
    - `thinking=off` (dropping `THINKING_OFF` once if a server rejects it and plain succeeds)
    - `prompt`-only keyed JSON by default, retrying once with `json_schema` on parse/OOV error
    - `RETRY_CAP_FACTOR=4` retry on `finish_reason == "length"`
    - Bounded exponential backoff on HTTP 429 + job-local adaptive wave concurrency (floor `1`)
    - Unified `LlmUsage` recording (`source="batch_job"`, `job_id=job_id`)
    """

    def __init__(self, cfg, model: str, *, client, stop, job_id: str, plan_id: str | None = None):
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
                        # Retry once without `THINKING_OFF`; only persist `body_off=True`
                        # once the plain request succeeds (matching `yes_no_image.ImageAsker`).
                        extra = None
                        dropped_thinking = True
                        continue
                    if response_format is not None:
                        self.schema_rejected = True
                        return _CallOutcome(rejected_schema=True, error=detail)
                    return _CallOutcome(error=f"Rejected (HTTP {status}): {detail}")
                if status == 413:
                    return _CallOutcome(error=f"Payload too large (HTTP 413): {detail}")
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
                            "Attribute tagger: could not record LlmUsage for provider %s",
                            self.cfg.id, exc_info=True,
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
        include_uncertain: bool,
        est_in_tokens: int,
    ) -> tuple[dict[str, Any], _CallOutcome]:
        """Prompt-only call with length retry (`RETRY_CAP_FACTOR`, clamped to `cfg.max_tokens`)
        and automatic `json_schema` retry on parse/OOV/missing-cell errors."""
        used_cap = min(max(1, cap), self.ceiling)
        outcome = await self._raw_request(messages, used_cap, response_format=None, est_in_tokens=est_in_tokens)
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
            outcome.content, rubric, cell_keys, task="attributes", include_uncertain=include_uncertain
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

        # Automatic `json_schema` retry on parse failure / OOV / missing keys.
        schema_fmt = vision_batching.build_json_schema(
            rubric, cell_keys, task="attributes", include_uncertain=include_uncertain
        )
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
                    messages, used_cap, response_format=schema_fmt, est_in_tokens=est_in_tokens
                )
                if outcome2.fatal_error or (outcome2.skip_fallback and not outcome2.rejected_schema):
                    return parsed, outcome2
                if outcome2.error:
                    return parsed, outcome

        parsed2 = vision_batching.parse_structured_response(
            outcome2.content, rubric, cell_keys, task="attributes", include_uncertain=include_uncertain
        )
        merged_cells = dict(parsed.get("cells") or {})
        merged_cells.update(parsed2.get("cells") or {})
        if cell_keys is None:
            valid = "_single" in merged_cells
        else:
            valid = all(k in merged_cells for k in cell_keys)
        merged = {
            **parsed2,
            "cells": merged_cells,
            "valid": valid,
        }
        if not valid and outcome2.finish_reason == "length" and used_cap >= self.ceiling:
            cutoff_msg = (
                f"Reply was cut off at the provider's {self.ceiling}-token limit; "
                "raise Max tokens in Settings → LLM Providers."
            )
            outcome2.error = cutoff_msg
            outcome2.skip_fallback = True
            merged["error"] = cutoff_msg
        return merged, outcome2


# ── DB helpers for run status & writing tagged rows ────────────────────────────


async def _in_flight(db: AsyncSession, tag_run_id: str) -> str | None:
    return await db.scalar(
        select(BackgroundJob.id)
        .where(
            BackgroundJob.job_type == JOB_TYPE,
            func.json_extract(BackgroundJob.config, "$.tag_run_id") == tag_run_id,
            BackgroundJob.status.in_(_ACTIVE),
        )
        .limit(1)
    )


async def _in_flight_run_ids(db: AsyncSession, run_ids: Sequence[str]) -> set[str]:
    if not run_ids:
        return set()
    wanted = set(run_ids)
    rows = (
        await db.execute(
            select(func.json_extract(BackgroundJob.config, "$.tag_run_id")).where(
                BackgroundJob.job_type == JOB_TYPE,
                BackgroundJob.status.in_(_ACTIVE),
            )
        )
    ).scalars().all()
    return {rid for rid in rows if rid in wanted}


async def settle_after_job(job_id: str, job_status: str, error: str | None = None) -> None:
    """Keep `AttributeTagRun.status` from staying stranded at `running`/`calibrating` when
    its `BackgroundJob` is cancelled while pending or fails before `_run_tag_job` finishes."""
    from backend.database import AsyncSessionLocal

    async with AsyncSessionLocal() as s:
        job = await s.get(BackgroundJob, job_id)
        if job is None:
            return
        tag_run_id = (job.config or {}).get("tag_run_id")
        if not isinstance(tag_run_id, str) or not tag_run_id:
            return
        run = await s.get(AttributeTagRun, tag_run_id)
        if run is None or run.status not in ("running", "calibrating"):
            return
        if run.last_job_id != job_id:
            return
        if job_status == "cancelled":
            run.status = "cancelled"
            run.error = None
        else:
            run.status = "paused_error"
            run.error = (error or "Attribute tag job stopped unexpectedly.")[:500]
        await s.commit()


async def reconcile_interrupted_tag_runs(db: AsyncSession) -> int:
    """On startup (right after `mark_interrupted_jobs`), move any `AttributeTagRun` left
    `running` or `calibrating` to `paused_error` so the user can resume cleanly."""
    rows = list(
        (
            await db.execute(
                select(AttributeTagRun).where(AttributeTagRun.status.in_(("running", "calibrating")))
            )
        ).scalars().all()
    )
    if not rows:
        return 0
    for run in rows:
        run.status = "paused_error"
        run.error = "Interrupted by server shutdown or restart. Resume to continue."
    await db.commit()
    return len(rows)


async def _write_image_prediction(
    session: AsyncSession,
    *,
    run: AttributeTagRun,
    image_id: str,
    expected_pixel_tag: str | None,
    axes_subset: Sequence[dict[str, Any]],
    prediction: dict[str, Any],
    used_fallback: bool,
    include_uncertain: bool = False,
) -> tuple[bool, str | None]:
    """Persist validated model predictions to `image_attributes` and `attribute_tag_results`.

    Returns `(written_ok, skip_or_error_reason)`. Guards against concurrent in-place
    pixel edits via `Image.pixel_tag` and preserves fresh manual rows (including explicit
    manual `[]` on `multi` axes) when `not run.overwrite_manual`.
    """
    live_row = (
        await session.execute(
            select(Image.id, Image.pixel_tag).where(
                Image.id == image_id, Image.dataset_id == run.dataset_id
            )
        )
    ).one_or_none()
    if live_row is None:
        return False, "image_deleted"
    if (live_row.pixel_tag or "") != (expected_pixel_tag or ""):
        return False, "pixels_changed"

    target_axis_ids = [ax["id"] for ax in axes_subset]
    live_axes = {
        a.id: a
        for a in (
            await session.execute(
                select(AttributeAxis).where(
                    AttributeAxis.dataset_id == run.dataset_id,
                    AttributeAxis.id.in_(target_axis_ids),
                )
            )
        ).scalars().all()
    }

    multi_axes = [ax for ax in axes_subset if ax.get("kind") == "multi"]
    fresh_manual_empty: set[tuple[str, str]] = set()
    if not run.overwrite_manual and multi_axes:
        fresh_manual_empty, _ = await _load_fresh_empty_multi_coverage(
            session, run.dataset_id, {image_id: live_row.pixel_tag or ""}, multi_axes
        )

    now = _now()
    clean_pred: dict[str, Any] = {}
    for ax in axes_subset:
        ax_key = ax["key"]
        if ax_key not in prediction:
            continue
        raw_val = prediction[ax_key]
        clean_pred[ax_key] = raw_val
        live_ax = live_axes.get(ax["id"])
        if live_ax is None:
            continue
        allowed_live = {
            v["key"] for v in (live_ax.allowed_values or []) if isinstance(v, dict) and v.get("key")
        }
        vals = [raw_val] if ax["kind"] == "single" else list(raw_val)
        vals = [v for v in vals if v in allowed_live]

        if not run.overwrite_manual:
            existing_rows = (
                await session.execute(
                    select(ImageAttribute.source, ImageAttribute.pixel_tag).where(
                        ImageAttribute.image_id == image_id,
                        ImageAttribute.axis_id == live_ax.id,
                    )
                )
            ).all()
            if not existing_rows:
                if (image_id, live_ax.id) in fresh_manual_empty:
                    continue
            elif any(
                src == "manual" and (ptag or "") == (live_row.pixel_tag or "")
                for src, ptag in existing_rows
            ):
                continue

        await session.execute(
            delete(ImageAttribute).where(
                ImageAttribute.image_id == image_id,
                ImageAttribute.axis_id == live_ax.id,
            )
        )
        for vkey in vals:
            session.add(
                ImageAttribute(
                    image_id=image_id,
                    axis_id=live_ax.id,
                    value_key=vkey,
                    source="model",
                    confidence=None,
                    model=run.model[:255],
                    rubric_hash=ax.get("rubric_hash") or live_ax.rubric_hash,
                    pixel_tag=live_row.pixel_tag,
                    tag_run_id=run.id,
                    updated_at=now,
                )
            )

    uncertain_flag = bool(prediction.get("uncertain", False)) if include_uncertain else False
    stored_pred = {**clean_pred, _PIXEL_TAG_META_KEY: live_row.pixel_tag}
    existing_res = await session.get(AttributeTagResult, (run.id, image_id))
    if existing_res is None:
        session.add(
            AttributeTagResult(
                tag_run_id=run.id,
                image_id=image_id,
                status="ok",
                predicted=stored_pred,
                uncertain=uncertain_flag,
                used_fallback=used_fallback,
                error=None,
                updated_at=now,
            )
        )
    else:
        merged_pred = dict(existing_res.predicted or {})
        merged_pred.update(stored_pred)
        existing_res.status = "ok"
        existing_res.predicted = merged_pred
        existing_res.uncertain = bool(existing_res.uncertain or uncertain_flag)
        existing_res.used_fallback = bool(existing_res.used_fallback or used_fallback)
        existing_res.error = None
        existing_res.updated_at = now
    return True, None


async def _write_image_failure(
    session: AsyncSession,
    *,
    run_id: str,
    image_id: str,
    error: str,
    used_fallback: bool = False,
) -> None:
    now = _now()
    existing = await session.get(AttributeTagResult, (run_id, image_id))
    trimmed = error[:300]
    if existing is None:
        session.add(
            AttributeTagResult(
                tag_run_id=run_id,
                image_id=image_id,
                status="failed",
                predicted=None,
                uncertain=False,
                used_fallback=used_fallback,
                error=trimmed,
                updated_at=now,
            )
        )
    else:
        existing.status = "failed"
        existing.used_fallback = bool(existing.used_fallback or used_fallback)
        existing.error = trimmed
        existing.updated_at = now


# ── Start, resume & background job worker ──────────────────────────────────────


async def start_run(
    db: AsyncSession,
    dataset_id: str,
    *,
    provider_id: str,
    model: str,
    axis_ids: Sequence[str] | None = None,
    mode: str = "calibration",
    batch_mode: str = "auto",
    calibration_size: int = DEFAULT_CALIBRATION_SIZE,
    overwrite_manual: bool = False,
    overwrite_fresh: bool = False,
    include_uncertain: bool = False,
    image_px: int | None = None,
    max_tokens_budget: int | None = None,
    image_ids: Sequence[str] | None = None,
    scope_spec: dict[str, Any] | None = None,
    label: str | None = None,
    extra_config: dict[str, Any] | None = None,
    plan_id: str | None = None,
) -> dict[str, Any]:
    """Create an `AttributeTagRun` and queue its first background job (calibration or full)."""
    await _require_dataset(db, dataset_id)
    clean_image_px = _validate_image_px(image_px)
    clean_model = (model or "").strip()
    provider = await check_eligible(db, provider_id, clean_model)
    axes = await _resolve_axes(db, dataset_id, axis_ids)
    axes_snap = _snapshot_axes(axes)

    if mode not in ("calibration", "full"):
        raise HTTPException(400, f"Invalid mode: {mode!r}")
    try:
        vision_batching.resolve_batch_mode(batch_mode, provider, clean_model)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    _resolved_ids, persisted_scope = validate_scope_args(
        dataset_id, image_ids=image_ids, scope_spec=scope_spec
    )
    cal_k = max(MIN_CALIBRATION_SIZE, min(MAX_CALIBRATION_SIZE, int(calibration_size)))

    scope_rows = await _resolve_scope_rows(
        db,
        dataset_id,
        image_ids=image_ids,
        scope_spec=scope_spec,
        include_clip=(mode == "calibration"),
    )
    needed_map = await compute_axes_needed(
        db,
        scope_rows,
        axes_snap,
        dataset_id=dataset_id,
        overwrite_manual=overwrite_manual,
        overwrite_fresh=overwrite_fresh,
    )
    needed_rows = [r for r in scope_rows if r["id"] in needed_map]
    if not needed_rows:
        return {
            "run_id": None,
            "job_id": None,
            "total": 0,
            "message": "All images in scope already have fresh attributes for the selected axes.",
        }

    run_id = str(uuid4())
    sampling_strategy: str | None = None
    if mode == "calibration":
        sample_ids, sampling_strategy = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: select_calibration_sample(needed_rows, cal_k, seed=run_id),
        )
        row_by_id = {r["id"]: r for r in needed_rows}
        target_rows = [row_by_id[iid] for iid in sample_ids if iid in row_by_id]
        for r in target_rows:
            r.pop("clip_embedding", None)
    else:
        target_rows = needed_rows

    run = AttributeTagRun(
        id=run_id,
        dataset_id=dataset_id,
        status="calibrating" if mode == "calibration" else "running",
        mode=mode,
        provider_id=provider.id,
        model=clean_model,
        batch_mode=batch_mode,
        axes_snapshot=axes_snap,
        scope_spec=persisted_scope,
        overwrite_manual=overwrite_manual,
        overwrite_fresh=overwrite_fresh,
        calibration_size=cal_k,
        max_tokens_budget=max_tokens_budget,
        total_images=len(target_rows),
        skipped_images=len(scope_rows) - len(needed_rows),
    )
    db.add(run)
    await db.flush()

    return await _enqueue_run_job(
        db,
        run,
        target_rows=target_rows,
        needed_map=needed_map,
        include_uncertain=include_uncertain,
        image_px=clean_image_px,
        label=label,
        extra_config={
            **(extra_config or {}),
            **({"sampling_strategy": sampling_strategy} if sampling_strategy else {}),
        },
        plan_id=plan_id,
    )


async def _validate_resume_preconditions(
    db: AsyncSession,
    run: AttributeTagRun,
    *,
    max_tokens_budget: int | None = None,
    clear_tokens_budget: bool = False,
    batch_mode: str | None = None,
    allow_promote: bool = True,
) -> tuple[OpenAIProvider, str, str, list[dict[str, Any]], dict[str, Any]]:
    """Shared eligibility, budget-argument, in-flight, and axis-drift checks for both
    `resume_run` and `estimate_resume_run`.

    Returns `(provider, requested_batch_mode, resolved_arm, axes_snap, last_job_cfg)`.
    """
    if clear_tokens_budget and max_tokens_budget is not None:
        raise HTTPException(400, "Cannot specify both max_tokens_budget and clear_tokens_budget.")
    if max_tokens_budget is not None and max_tokens_budget < 1:
        raise HTTPException(400, "max_tokens_budget must be positive")

    if await _in_flight(db, run.id):
        raise HTTPException(409, "This tag run already has a job queued or running.")
    if run.provider_id is None:
        raise HTTPException(409, "This run's provider was deleted. Start a new tag run.")
    provider = await check_eligible(db, run.provider_id, run.model)

    if run.status == "calibration_ready" and not allow_promote:
        raise HTTPException(
            409,
            "Calibration is already ready for review; promote it to a full run explicitly "
            "from the tagger rather than retrying an earlier job.",
        )

    requested_batch_mode = batch_mode if batch_mode is not None else run.batch_mode
    try:
        resolved_arm = vision_batching.resolve_batch_mode(requested_batch_mode, provider, run.model)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    axes_snap = list(run.axes_snapshot or [])
    if not axes_snap:
        raise HTTPException(409, "This tag run has no saved axes snapshot.")

    # Refuse resuming when an axis was deleted or its rubric/values changed since the
    # run started (cosmetic edits to display_name/sort_order keep rubric_hash intact).
    live_axes = {
        a.id: a
        for a in (
            await db.execute(
                select(AttributeAxis).where(
                    AttributeAxis.dataset_id == run.dataset_id,
                    AttributeAxis.id.in_([ax["id"] for ax in axes_snap]),
                )
            )
        ).scalars().all()
    }
    deleted_keys: list[str] = []
    changed_keys: list[str] = []
    for ax in axes_snap:
        live = live_axes.get(ax["id"])
        if live is None:
            deleted_keys.append(str(ax.get("key") or ax["id"]))
        elif (live.rubric_hash or "") != (ax.get("rubric_hash") or ""):
            changed_keys.append(live.key)
    if deleted_keys or changed_keys:
        parts: list[str] = []
        if deleted_keys:
            parts.append(f"deleted axis(es): {', '.join(deleted_keys)}")
        if changed_keys:
            parts.append(f"edited rubric/values on: {', '.join(changed_keys)}")
        raise HTTPException(
            409,
            "Cannot resume this tag run because its axes changed since it started "
            f"({'; '.join(parts)}). Start a new calibration or tag run to use the updated definitions.",
        )

    last_job_cfg: dict[str, Any] = {}
    if run.last_job_id:
        last_job = await db.get(BackgroundJob, run.last_job_id)
        if last_job is not None and isinstance(last_job.config, dict):
            last_job_cfg = last_job.config

    return provider, requested_batch_mode, resolved_arm, axes_snap, last_job_cfg


async def estimate_resume_run(
    db: AsyncSession,
    run: AttributeTagRun,
    *,
    max_tokens_budget: int | None = None,
    clear_tokens_budget: bool = False,
    batch_mode: str | None = None,
    image_px: int | None = None,
) -> dict[str, Any]:
    """Pre-resume / pre-promote estimator for an existing `AttributeTagRun`."""
    from backend.services.caption_setup import provider_warning

    clean_image_px = _validate_image_px(image_px)
    if run.id in _resuming_runs:
        raise HTTPException(409, "This tag run is already being resumed.")

    provider, requested_batch_mode, resolved_arm, axes_snap, last_job_cfg = (
        await _validate_resume_preconditions(
            db,
            run,
            max_tokens_budget=max_tokens_budget,
            clear_tokens_budget=clear_tokens_budget,
            batch_mode=batch_mode,
            allow_promote=True,
        )
    )

    clean_model = (run.model or "").strip()
    effective_include_uncertain = bool(last_job_cfg.get("include_uncertain", False))
    effective_image_px_override = (
        clean_image_px if clean_image_px is not None else _parse_config_image_px(last_job_cfg)
    )
    single_px, cell_px, sheet_px, effective_px = resolve_image_sizing(
        provider, resolved_arm, effective_image_px_override
    )
    promoting_to_full = run.status == "calibration_ready"
    effective_mode = "full" if promoting_to_full else run.mode

    res_rows = (
        await db.execute(
            select(AttributeTagResult.image_id, AttributeTagResult.status).where(
                AttributeTagResult.tag_run_id == run.id,
                AttributeTagResult.status.in_(("ok", "failed")),
            )
        )
    ).all()
    done_ids = {iid for iid, st in res_rows if st == "ok"}
    prev_failed_ids = {iid for iid, st in res_rows if st == "failed"}

    scope_rows = await _resolve_scope_rows(
        db,
        run.dataset_id,
        scope_spec=run.scope_spec,
        include_clip=False,
    )
    remaining_scope = [r for r in scope_rows if r["id"] not in done_ids]
    needed_map = await compute_axes_needed(
        db,
        remaining_scope,
        axes_snap,
        dataset_id=run.dataset_id,
        overwrite_manual=run.overwrite_manual,
        overwrite_fresh=run.overwrite_fresh,
    )
    candidate_rows = [r for r in remaining_scope if r["id"] in needed_map]
    untried_rows = [r for r in candidate_rows if r["id"] not in prev_failed_ids]
    retry_failed_rows = [r for r in candidate_rows if r["id"] in prev_failed_ids]

    if effective_mode == "calibration":
        rem_k = max(0, int(run.calibration_size) - len(done_ids))
        effective_rows = (untried_rows + retry_failed_rows)[:rem_k]
    else:
        effective_rows = untried_rows + retry_failed_rows

    for r in effective_rows:
        r["prev_failed"] = r["id"] in prev_failed_ids

    total_in_scope = len(scope_rows)
    images_already_fresh = total_in_scope - len(candidate_rows)

    per_axis_needed: dict[str, int] = {ax["key"]: 0 for ax in axes_snap}
    for r in effective_rows:
        for ax in needed_map[r["id"]]:
            per_axis_needed[ax["key"]] = per_axis_needed.get(ax["key"], 0) + 1

    est_batches, est_in, est_out = _estimate_batches_and_tokens(
        provider,
        clean_model,
        resolved_arm,
        effective_rows,
        needed_map,
        include_uncertain=effective_include_uncertain,
        image_px=effective_image_px_override,
    )
    est_total = est_in + est_out

    host = urlparse(provider.base_url).hostname or provider.base_url
    remote = _is_remote(provider.base_url)
    billed = provider_is_billed(provider)
    warning = provider_warning(remote, billed, host)

    thresholds = await get_thresholds(db)
    daily_used = await chat_runner.billed_used(db) if billed else 0
    daily_budget = int(thresholds.analyst_daily_budget_tokens)
    daily_remaining = max(0, daily_budget - daily_used) if billed else None

    tokens_used = int(run.tokens_in or 0) + int(run.tokens_out or 0)
    current_max_tokens_budget = run.max_tokens_budget
    effective_max_tokens_budget = (
        None
        if clear_tokens_budget
        else (max_tokens_budget if max_tokens_budget is not None else run.max_tokens_budget)
    )
    cap_already_reached = bool(
        effective_max_tokens_budget is not None and tokens_used >= effective_max_tokens_budget
    )
    exceeds_run_budget = bool(
        effective_max_tokens_budget is not None and (tokens_used + est_total) > effective_max_tokens_budget
    )

    stored_probe = (provider.vision_probe or {}).get(clean_model) if isinstance(provider.vision_probe, dict) else None
    vision_regime = stored_probe.get("vision_regime") if isinstance(stored_probe, dict) else None
    recommended_batch_mode = stored_probe.get("recommended_batch_mode") if isinstance(stored_probe, dict) else None

    return {
        "run_id": run.id,
        "dataset_id": run.dataset_id,
        "provider_id": provider.id,
        "model": clean_model,
        "mode": effective_mode,
        "requested_batch_mode": requested_batch_mode,
        "resolved_batch_mode": resolved_arm,
        "image_px": effective_image_px_override,
        "effective_image_px": effective_px,
        "single_px": single_px,
        "cell_px": cell_px,
        "sheet_px": sheet_px,
        "vision_regime": vision_regime,
        "recommended_batch_mode": recommended_batch_mode,
        "total_in_scope": total_in_scope,
        "images_to_tag": len(effective_rows),
        "images_already_fresh": images_already_fresh,
        "per_axis_needed": per_axis_needed,
        "estimated_batches": est_batches,
        "estimated_tokens_in": est_in,
        "estimated_tokens_out": est_out,
        "estimated_total_tokens": est_total,
        "billed": billed,
        "daily_used": daily_used,
        "daily_budget": daily_budget,
        "daily_remaining": daily_remaining,
        "exceeds_daily_budget": bool(billed and (daily_used + est_total > daily_budget)),
        "max_tokens_budget": effective_max_tokens_budget,
        "exceeds_run_budget": exceeds_run_budget,
        "tokens_used": tokens_used,
        "current_max_tokens_budget": current_max_tokens_budget,
        "effective_max_tokens_budget": effective_max_tokens_budget,
        "cap_already_reached": cap_already_reached,
        "provider_name": provider.name,
        "provider_warning": warning,
        "is_remote": remote,
        "promoting_to_full": promoting_to_full,
    }


async def resume_run(
    db: AsyncSession,
    run: AttributeTagRun,
    *,
    max_tokens_budget: int | None = None,
    clear_tokens_budget: bool = False,
    batch_mode: str | None = None,
    include_uncertain: bool | None = None,
    image_px: int | None = None,
    label: str | None = None,
    label_prefix: str = "",
    allow_promote: bool = True,
    extra_config: dict[str, Any] | None = None,
    plan_id: str | None = None,
) -> dict[str, Any]:
    """Resume a paused/cancelled/failed run, or promote `calibration_ready` to full tagging."""
    clean_image_px = _validate_image_px(image_px)
    if clear_tokens_budget and max_tokens_budget is not None:
        raise HTTPException(400, "Cannot specify both max_tokens_budget and clear_tokens_budget.")
    if run.id in _resuming_runs:
        raise HTTPException(409, "This tag run is already being resumed.")
    _resuming_runs.add(run.id)
    try:
        _provider, _req_mode, _resolved_arm, axes_snap, last_job_cfg = (
            await _validate_resume_preconditions(
                db,
                run,
                max_tokens_budget=max_tokens_budget,
                clear_tokens_budget=clear_tokens_budget,
                batch_mode=batch_mode,
                allow_promote=allow_promote,
            )
        )

        effective_include_uncertain = (
            include_uncertain
            if include_uncertain is not None
            else bool(last_job_cfg.get("include_uncertain", False))
        )
        effective_image_px = (
            clean_image_px if clean_image_px is not None else _parse_config_image_px(last_job_cfg)
        )
        if label is not None:
            effective_label = label.strip() or None
        else:
            prev_custom = last_job_cfg.get("custom_label")
            effective_label = prev_custom if isinstance(prev_custom, str) and prev_custom.strip() else None

        if batch_mode is not None:
            run.batch_mode = batch_mode
        if clear_tokens_budget:
            run.max_tokens_budget = None
        elif max_tokens_budget is not None:
            run.max_tokens_budget = max_tokens_budget

        if run.status == "calibration_ready":
            run.mode = "full"

        res_rows = (
            await db.execute(
                select(AttributeTagResult.image_id, AttributeTagResult.status).where(
                    AttributeTagResult.tag_run_id == run.id,
                    AttributeTagResult.status.in_(("ok", "failed")),
                )
            )
        ).all()
        done_ids = {iid for iid, st in res_rows if st == "ok"}
        prev_failed_ids = {iid for iid, st in res_rows if st == "failed"}

        scope_rows = await _resolve_scope_rows(
            db,
            run.dataset_id,
            scope_spec=run.scope_spec,
            include_clip=(run.mode == "calibration"),
        )
        remaining_scope = [r for r in scope_rows if r["id"] not in done_ids]
        needed_map = await compute_axes_needed(
            db,
            remaining_scope,
            axes_snap,
            dataset_id=run.dataset_id,
            overwrite_manual=run.overwrite_manual,
            overwrite_fresh=run.overwrite_fresh,
        )
        candidate_rows = [r for r in remaining_scope if r["id"] in needed_map]
        untried_rows = [r for r in candidate_rows if r["id"] not in prev_failed_ids]
        retry_failed_rows = [r for r in candidate_rows if r["id"] in prev_failed_ids]

        if run.mode == "calibration":
            rem_k = max(0, run.calibration_size - len(done_ids))
            if rem_k == 0 or not candidate_rows:
                run.status = "calibration_ready"
                run.error = None
                await db.commit()
                return {
                    "run_id": run.id,
                    "job_id": None,
                    "total": 0,
                    "message": "Calibration sample is already complete.",
                }
            picked_rows: list[dict[str, Any]] = []
            if untried_rows:
                if len(untried_rows) > rem_k:
                    sample_ids, _ = await asyncio.get_running_loop().run_in_executor(
                        None, lambda: select_calibration_sample(untried_rows, rem_k, seed=run.id)
                    )
                    by_id = {r["id"]: r for r in untried_rows}
                    picked_rows.extend(by_id[iid] for iid in sample_ids if iid in by_id)
                else:
                    picked_rows.extend(untried_rows)
            rem_after_untried = rem_k - len(picked_rows)
            if rem_after_untried > 0 and retry_failed_rows:
                if len(retry_failed_rows) > rem_after_untried:
                    sample_ids, _ = await asyncio.get_running_loop().run_in_executor(
                        None,
                        lambda: select_calibration_sample(
                            retry_failed_rows, rem_after_untried, seed=run.id
                        ),
                    )
                    by_id = {r["id"]: r for r in retry_failed_rows}
                    picked_rows.extend(by_id[iid] for iid in sample_ids if iid in by_id)
                else:
                    picked_rows.extend(retry_failed_rows)
            target_rows = picked_rows
            for r in target_rows:
                r.pop("clip_embedding", None)
        else:
            target_rows = untried_rows + retry_failed_rows

        for r in target_rows:
            r["prev_failed"] = r["id"] in prev_failed_ids

        if not target_rows:
            run.status = "calibration_ready" if run.mode == "calibration" else "completed"
            run.error = None
            await db.commit()
            return {
                "run_id": run.id,
                "job_id": None,
                "total": 0,
                "message": "Every image in this run is already tagged.",
            }

        run.status = "calibrating" if run.mode == "calibration" else "running"
        run.error = None
        run.total_images = len(done_ids) + len(target_rows)
        await db.flush()

        eff_plan_id = plan_id
        if eff_plan_id is None and isinstance(extra_config, dict):
            raw_pid = extra_config.get("analyst_plan_id")
            if isinstance(raw_pid, str) and raw_pid:
                eff_plan_id = raw_pid
        return await _enqueue_run_job(
            db,
            run,
            target_rows=target_rows,
            needed_map=needed_map,
            include_uncertain=effective_include_uncertain,
            image_px=effective_image_px,
            label=effective_label,
            label_prefix=label_prefix,
            extra_config=extra_config,
            plan_id=eff_plan_id,
        )
    finally:
        _resuming_runs.discard(run.id)


async def _enqueue_run_job(
    db: AsyncSession,
    run: AttributeTagRun,
    *,
    target_rows: list[dict[str, Any]],
    needed_map: dict[str, list[dict[str, Any]]],
    include_uncertain: bool,
    image_px: int | None = None,
    label: str | None = None,
    label_prefix: str = "",
    extra_config: dict[str, Any] | None = None,
    plan_id: str | None = None,
) -> dict[str, Any]:
    n = len(target_rows)
    phase = run.mode
    kind_word = "Calibrate attributes" if phase == "calibration" else "Tag attributes"
    auto = f"{kind_word}: {run.model} — {n} image{'s' if n != 1 else ''}"
    clean_label = (label or "").strip() or None
    eff_plan_id = plan_id
    if eff_plan_id is None and isinstance(extra_config, dict):
        raw_pid = extra_config.get("analyst_plan_id")
        if isinstance(raw_pid, str) and raw_pid:
            eff_plan_id = raw_pid
    # Config key MUST be `tag_run_id` (NEVER `run_id`, which ComfyUI runs own).
    job_config: dict[str, Any] = {
        "tag_run_id": run.id,
        "phase": phase,
        "include_uncertain": include_uncertain,
        **({"image_px": image_px} if image_px is not None else {}),
        **({"custom_label": clean_label} if clean_label else {}),
        **(extra_config or {}),
    }
    job = BackgroundJob(
        job_type=JOB_TYPE,
        label=(label_prefix + (clean_label or auto))[:_LABEL_MAX],
        dataset_id=run.dataset_id,
        total_items=n,
        config=job_config,
    )
    db.add(job)
    await db.flush()
    run.last_job_id = job.id
    await db.commit()

    run_id = run.id
    items_payload = [
        {
            "id": r["id"],
            "filename": r["filename"],
            "width": r["width"],
            "height": r["height"],
            "axis_ids": [ax["id"] for ax in needed_map[r["id"]]],
            "prev_failed": bool(r.get("prev_failed", False)),
        }
        for r in target_rows
    ]

    async def _run(job_id: str) -> None:
        await _run_tag_job(
            job_id,
            run_id,
            items_payload,
            include_uncertain=include_uncertain,
            image_px=image_px,
            plan_id=eff_plan_id,
        )

    await job_queue.enqueue(job, _run)
    return {"run_id": run.id, "job_id": job.id, "total": n}


@dataclass
class _BatchResult:
    batch: list[dict[str, Any]]
    axes_subset: list[dict[str, Any]]
    live_skipped: int
    out_of_tree_items: list[dict[str, Any]]
    valid_items: list[tuple[dict[str, Any], str]]
    resolved_preds: dict[str, tuple[dict[str, Any], bool]]
    item_errors: dict[str, tuple[str, bool]]
    fallback_count: int
    batch_fatal: bool
    fatal_error: str | None


async def _run_tag_job(
    job_id: str,
    tag_run_id: str,
    items_payload: list[dict[str, Any]],
    *,
    include_uncertain: bool = False,
    image_px: int | None = None,
    plan_id: str | None = None,
) -> None:
    from backend.database import AsyncSessionLocal
    from backend.workers.progress import broadcaster

    async def _fail_early(msg: str) -> None:
        async with AsyncSessionLocal() as s:
            r = await s.get(AttributeTagRun, tag_run_id)
            if r is not None and r.status in ("running", "calibrating"):
                r.status = "failed"
                r.error = msg[:500]
                await s.commit()

    async with AsyncSessionLocal() as s:
        run = await s.get(AttributeTagRun, tag_run_id)
        if run is None:
            raise RuntimeError("The attribute tag run was deleted before it started.")
        if not run.provider_id:
            run.status = "failed"
            run.error = "Provider was deleted before the run started."
            await s.commit()
            raise RuntimeError(run.error)
        prov = await s.get(OpenAIProvider, run.provider_id)
        if prov is None:
            run.status = "failed"
            run.error = "Provider was deleted before the run started."
            await s.commit()
            raise RuntimeError(run.error)
        elig_err = eligibility_error(prov, run.model)
        if elig_err:
            run.status = "failed"
            run.error = elig_err[:500]
            await s.commit()
            raise RuntimeError(f"The tag run did not start: {elig_err}")

        cfg = chat_runner.provider_snapshot(prov, run.model)
        resolved_arm = vision_batching.resolve_batch_mode(run.batch_mode, prov, run.model)
        dataset_id = run.dataset_id
        provider_id = run.provider_id
        model = run.model
        overwrite_manual = bool(run.overwrite_manual)
        overwrite_fresh = bool(run.overwrite_fresh)
        axes_by_id = {ax["id"]: ax for ax in (run.axes_snapshot or [])}
        effective_override_px = image_px
        if effective_override_px is None:
            job_row_init = await s.get(BackgroundJob, job_id)
            effective_override_px = _parse_config_image_px(
                job_row_init.config if job_row_init is not None else None
            )
        single_px, cell_px, sheet_px, effective_px = resolve_image_sizing(
            prov, resolved_arm, effective_override_px
        )
        tok_single = _provider_image_tokens_at(prov, model, single_px)
        tok_cell = _provider_image_tokens_at(prov, model, cell_px)
        tok_sheet = _provider_image_tokens_at(prov, model, sheet_px)
        plan_has_cap = False
        if plan_id:
            plan_row = await s.get(AnalystPlan, plan_id)
            plan_has_cap = plan_row is not None and plan_row.max_tokens_budget is not None
        has_budget_cap = run.max_tokens_budget is not None or plan_has_cap or cfg.billed

    try:
        await llm_server.prepare_gpu_for_local_llm(cfg.base_url)
    except Exception as exc:
        await _fail_early(f"GPU preparation failed: {exc}")
        raise

    client = openai_compat_captioner.make_client(cfg.base_url, cfg.api_key, cfg.timeout_s)
    if client is None:
        await _fail_early("The openai package is not installed on this server.")
        raise RuntimeError("The openai package is not installed on this server.")

    needed_map = {
        it["id"]: [axes_by_id[aid] for aid in it["axis_ids"] if aid in axes_by_id]
        for it in items_payload
    }
    batches = _pack_by_axes_signature(items_payload, needed_map, resolved_arm)

    halt_reason: str | None = None
    paused_reason: str | None = None  # "budget" | "error"
    stop = lambda: job_queue.cancel_requested(job_id) or halt_reason is not None or paused_reason is not None  # noqa: E731
    caller = _BatchCaller(cfg, model, client=client, stop=stop, job_id=job_id, plan_id=plan_id)

    total = len(items_payload)
    done_count = 0
    tagged_this_job = 0
    failed_this_job = 0
    skipped_this_job = 0
    fallback_this_job = 0
    consecutive_errors = 0
    failed_details: list[dict[str, str]] = []
    start_time = time.monotonic()

    def _record_fail_detail(img_id: str, filename: str, err: str) -> None:
        if len(failed_details) < _MAX_FAILED_DETAILS:
            failed_details.append({"image_id": img_id, "file": filename, "error": err[:300]})

    async def _check_budgets_and_provider() -> tuple[str | None, str | None]:
        """Return `(halt_err, pause_budget_err)`."""
        async with AsyncSessionLocal() as s:
            prov_now = await s.get(OpenAIProvider, provider_id)
            if prov_now is None:
                return "The provider was deleted mid-run.", None
            err_now = eligibility_error(prov_now, model)
            if err_now:
                return err_now, None
            run_now = await s.get(AttributeTagRun, tag_run_id)
            if run_now is None:
                return "The tag run was deleted mid-run.", None
            active_budget = run_now.max_tokens_budget
            used_run_tokens = int(run_now.tokens_in or 0) + int(run_now.tokens_out or 0)
            if active_budget is not None and used_run_tokens >= active_budget:
                return None, (
                    f"Reached run token budget ({used_run_tokens:,} / {active_budget:,} tokens). "
                    "Raise the budget and resume to continue."
                )
            if plan_id:
                plan_now = await s.get(AnalystPlan, plan_id)
                if plan_now is not None and plan_now.max_tokens_budget is not None:
                    plan_used = await chat_runner.billed_used_for_plan(
                        s, plan_id, include_free=not cfg.billed
                    )
                    if plan_used >= plan_now.max_tokens_budget:
                        return None, (
                            f"Reached plan token budget ({plan_used:,} / "
                            f"{plan_now.max_tokens_budget:,} tokens). "
                            "Raise or clear the plan budget and resume to continue."
                        )
            if cfg.billed:
                thresholds = await get_thresholds(s)
                day_used = await chat_runner.billed_used(s)
                if day_used >= thresholds.analyst_daily_budget_tokens:
                    return None, (
                        f"Reached daily billed token budget ({day_used:,} / "
                        f"{thresholds.analyst_daily_budget_tokens:,} tokens). "
                        "Raise the daily budget in Settings → Analyst or resume tomorrow."
                    )
        return None, None

    loop = asyncio.get_running_loop()

    async def _execute_one_batch(
        batch: list[dict[str, Any]],
        axes_subset: list[dict[str, Any]],
    ) -> _BatchResult:
        # Re-read live `Image` rows right before encoding so moved/deleted/already-tagged
        # images are never billed and `expected_pixel_tag` reflects the exact pixels sent.
        batch_ids = [it["id"] for it in batch]
        async with AsyncSessionLocal() as s:
            live_rows = {
                r.id: r
                for r in (
                    await s.execute(
                        select(Image.id, Image.filename, Image.file_path, Image.pixel_tag).where(
                            Image.dataset_id == dataset_id,
                            Image.id.in_(batch_ids),
                        )
                    )
                ).all()
            }
            done_in_run = set(
                (
                    await s.execute(
                        select(AttributeTagResult.image_id).where(
                            AttributeTagResult.tag_run_id == tag_run_id,
                            AttributeTagResult.image_id.in_(batch_ids),
                            AttributeTagResult.status == "ok",
                        )
                    )
                ).scalars().all()
            )
            live_candidates = [
                {
                    "id": live_rows[it["id"]].id,
                    "filename": live_rows[it["id"]].filename,
                    "file_path": live_rows[it["id"]].file_path,
                    "pixel_tag": live_rows[it["id"]].pixel_tag,
                }
                for it in batch
                if it["id"] in live_rows and it["id"] not in done_in_run
            ]
            still_needed = await compute_axes_needed(
                s,
                live_candidates,
                axes_subset,
                dataset_id=dataset_id,
                overwrite_manual=overwrite_manual,
                overwrite_fresh=overwrite_fresh,
            )

        active_items = [c for c in live_candidates if c["id"] in still_needed]
        live_skipped = len(batch) - len(active_items)

        # Path containment gate BEFORE any pixel leaves the machine.
        valid_items: list[tuple[dict[str, Any], str]] = []
        out_of_tree_items: list[dict[str, Any]] = []
        for it in active_items:
            cpath = contained_path(
                it["file_path"], settings.datasets_dir, context="attribute tag", ident=it["id"]
            )
            if cpath is None:
                out_of_tree_items.append(it)
            else:
                valid_items.append((it, str(cpath)))

        rubric = vision_batching.rubric_from_axes(axes_subset)
        n_valid = len(valid_items)
        resolved_preds: dict[str, tuple[dict[str, Any], bool]] = {}
        item_errors: dict[str, tuple[str, bool]] = {}
        fallback_count = 0
        batch_fatal = False
        fatal_error: str | None = None

        if n_valid > 0 and not stop():
            effective_arm = "1x1" if n_valid == 1 else resolved_arm
            batch_cap = min(
                caller.ceiling,
                max(MIN_BATCH_OUTPUT_CAP, n_valid * DEFAULT_MAX_TOKENS_PER_ITEM),
            )
            cell_keys: list[str] | None = None
            encoded_ok = True
            urls: list[str] = []
            est_img_toks = tok_cell
            try:
                if effective_arm == "1x1":
                    urls = [
                        await loop.run_in_executor(
                            None, openai_compat_captioner.encode_data_url, valid_items[0][1], single_px
                        )
                    ]
                    est_img_toks = tok_single
                elif effective_arm == "multi_part":
                    cell_keys = vision_batching.grid_cell_labels(1, n_valid)
                    urls = await loop.run_in_executor(
                        None,
                        lambda: vision_batching.encode_multi_part_urls(
                            [p for _, p in valid_items], max_px=cell_px
                        ),
                    )
                    est_img_toks = tok_cell * n_valid
                else:
                    _bs, cols, rows = vision_batching.arm_geometry(effective_arm)
                    sheet_url, active_labels, _meta = await loop.run_in_executor(
                        None,
                        lambda: vision_batching.build_contact_sheet(
                            [p for _, p in valid_items], cols, rows, sheet_px=sheet_px
                        ),
                    )
                    cell_keys = active_labels
                    urls = [sheet_url]
                    est_img_toks = tok_sheet
            except Exception as exc:  # noqa: BLE001 — unreadable file falls back per-image
                encoded_ok = False
                if n_valid == 1:
                    item_errors[valid_items[0][0]["id"]] = (f"Could not read image: {exc}", False)
                else:
                    cell_keys = vision_batching.grid_cell_labels(1, n_valid)

            batch_parsed: dict[str, Any] = {"valid": False, "cells": {}, "cell_errors": {}}
            batch_outcome = _CallOutcome()
            if encoded_ok:
                sys_p, usr_p = vision_batching.build_prompt(
                    rubric, cell_keys, task="attributes", include_uncertain=include_uncertain, arm=effective_arm
                )
                msgs = vision_batching.build_messages(
                    urls, cell_keys, sys_p, usr_p, arm=effective_arm
                )
                est_in = est_img_toks + chat_runner.estimate_tokens(len(sys_p) + len(usr_p))
                try:
                    batch_parsed, batch_outcome = await caller.call_and_parse(
                        msgs, rubric, cell_keys,
                        cap=batch_cap,
                        include_uncertain=include_uncertain,
                        est_in_tokens=est_in,
                    )
                except llm_limiter.SlotSkipped:
                    return _BatchResult(
                        batch, axes_subset, live_skipped, out_of_tree_items, valid_items,
                        resolved_preds, item_errors, fallback_count, False, None,
                    )
                if batch_outcome.fatal_error:
                    batch_fatal = True
                    fatal_error = batch_outcome.error

            if not batch_fatal:
                if effective_arm == "1x1":
                    it_only = valid_items[0][0]
                    if "_single" in (batch_parsed.get("cells") or {}):
                        resolved_preds[it_only["id"]] = (batch_parsed["cells"]["_single"], False)
                    elif it_only["id"] not in item_errors:
                        err_msg = batch_outcome.error or str(batch_parsed.get("error") or "Invalid response")
                        item_errors[it_only["id"]] = (err_msg, False)
                else:
                    assert cell_keys is not None
                    cells = batch_parsed.get("cells") or {}
                    missing_items: list[tuple[dict[str, Any], str]] = []
                    for ck, (it, cpath) in zip(cell_keys, valid_items):
                        if ck in cells and cells[ck] is not None:
                            resolved_preds[it["id"]] = (cells[ck], False)
                        else:
                            missing_items.append((it, cpath))

                    if missing_items and not stop():
                        if batch_outcome.skip_fallback:
                            err_msg = batch_outcome.error or "Batch request failed"
                            for fb_it, _fb_path in missing_items:
                                item_errors[fb_it["id"]] = (err_msg, False)
                        else:
                            fb_cap = min(
                                caller.ceiling,
                                max(MIN_BATCH_OUTPUT_CAP, len(axes_subset) * 64),
                            )
                            fb_sys, fb_usr = vision_batching.build_prompt(
                                rubric, None, task="attributes", include_uncertain=include_uncertain, arm="1x1"
                            )
                            for fb_it, fb_path in missing_items:
                                if stop():
                                    break
                                try:
                                    fb_url = await loop.run_in_executor(
                                        None, openai_compat_captioner.encode_data_url, fb_path, single_px
                                    )
                                except Exception as exc:  # noqa: BLE001
                                    item_errors[fb_it["id"]] = (f"Could not read image: {exc}", True)
                                    fallback_count += 1
                                    continue
                                fb_msgs = vision_batching.build_messages([fb_url], None, fb_sys, fb_usr, arm="1x1")
                                fb_est_in = tok_single + chat_runner.estimate_tokens(len(fb_sys) + len(fb_usr))
                                try:
                                    fb_parsed, fb_out = await caller.call_and_parse(
                                        fb_msgs, rubric, None,
                                        cap=fb_cap,
                                        include_uncertain=include_uncertain,
                                        est_in_tokens=fb_est_in,
                                    )
                                except llm_limiter.SlotSkipped:
                                    break
                                if fb_out.fatal_error:
                                    batch_fatal = True
                                    fatal_error = fb_out.error
                                    break
                                if "_single" in (fb_parsed.get("cells") or {}):
                                    resolved_preds[fb_it["id"]] = (fb_parsed["cells"]["_single"], True)
                                    fallback_count += 1
                                else:
                                    err_msg = fb_out.error or str(fb_parsed.get("error") or "Fallback failed")
                                    item_errors[fb_it["id"]] = (err_msg, True)
                                    fallback_count += 1

        return _BatchResult(
            batch=batch,
            axes_subset=axes_subset,
            live_skipped=live_skipped,
            out_of_tree_items=out_of_tree_items,
            valid_items=valid_items,
            resolved_preds=resolved_preds,
            item_errors=item_errors,
            fallback_count=fallback_count,
            batch_fatal=batch_fatal,
            fatal_error=fatal_error,
        )

    try:
        idx = 0
        while idx < len(batches):
            if job_queue.cancel_requested(job_id):
                break
            h_err, b_err = await _check_budgets_and_provider()
            if h_err:
                halt_reason = h_err
                break
            if b_err:
                paused_reason = "budget"
                halt_reason = b_err
                break

            # Use job-local adaptive wave concurrency (floor 1 on HTTP 429); stay serial
            # when a token budget cap is active so budget pauses land cleanly between batches.
            wave_size = 1 if has_budget_cap else caller.effective_wave_size()
            wave = batches[idx:idx + wave_size]
            idx += len(wave)

            prev_in, prev_out, prev_cached = caller.tokens_in, caller.tokens_out, caller.tokens_cached
            if len(wave) == 1:
                wave_results = [await _execute_one_batch(wave[0][0], wave[0][1])]
            else:
                wave_results = list(
                    await asyncio.gather(*(_execute_one_batch(b, ax) for b, ax in wave))
                )

            delta_in = caller.tokens_in - prev_in
            delta_out = caller.tokens_out - prev_out
            delta_cached = caller.tokens_cached - prev_cached

            wave_fatal = False
            async with AsyncSessionLocal() as session:
                run_row = await session.get(AttributeTagRun, tag_run_id)
                if run_row is None:
                    halt_reason = "The tag run was deleted mid-run."
                    break

                wave_fallback_cells = 0
                wave_skipped_total = 0

                for br in wave_results:
                    if br.batch_fatal:
                        wave_fatal = True
                        paused_reason = "error"
                        halt_reason = br.fatal_error

                    batch_successes = 0
                    batch_errors = 0

                    if br.live_skipped:
                        skipped_this_job += br.live_skipped
                        wave_skipped_total += br.live_skipped
                        done_count += br.live_skipped

                    for oot in br.out_of_tree_items:
                        await _write_image_failure(
                            session, run_id=tag_run_id, image_id=oot["id"], error=OUT_OF_TREE_SEND_MSG
                        )
                        _record_fail_detail(oot["id"], oot["filename"], OUT_OF_TREE_SEND_MSG)
                        failed_this_job += 1
                        batch_errors += 1
                        done_count += 1

                    for it, _cpath in br.valid_items:
                        iid = it["id"]
                        if iid in br.resolved_preds:
                            pred, used_fb = br.resolved_preds[iid]
                            ok_w, _skip_reason = await _write_image_prediction(
                                session,
                                run=run_row,
                                image_id=iid,
                                expected_pixel_tag=it["pixel_tag"],
                                axes_subset=br.axes_subset,
                                prediction=pred,
                                used_fallback=used_fb,
                                include_uncertain=include_uncertain,
                            )
                            if ok_w:
                                tagged_this_job += 1
                                batch_successes += 1
                            else:
                                skipped_this_job += 1
                                wave_skipped_total += 1
                            done_count += 1
                        elif iid in br.item_errors:
                            err_msg, used_fb = br.item_errors[iid]
                            await _write_image_failure(
                                session, run_id=tag_run_id, image_id=iid, error=err_msg, used_fallback=used_fb
                            )
                            _record_fail_detail(iid, it["filename"], err_msg)
                            failed_this_job += 1
                            batch_errors += 1
                            done_count += 1

                    fallback_this_job += br.fallback_count
                    wave_fallback_cells += br.fallback_count

                    if batch_successes > 0:
                        consecutive_errors = 0
                    elif batch_errors > 0 and not br.batch_fatal:
                        consecutive_errors += 1
                        if consecutive_errors >= MAX_CONSECUTIVE_ERRORS:
                            paused_reason = "error"
                            halt_reason = (
                                f"Paused after {consecutive_errors} consecutive failed batches. "
                                "Check provider connectivity/model logs, then resume."
                            )

                run_row.tokens_in = int(run_row.tokens_in or 0) + delta_in
                run_row.tokens_out = int(run_row.tokens_out or 0) + delta_out
                run_row.tokens_cached = int(run_row.tokens_cached or 0) + delta_cached
                run_row.skipped_images = int(run_row.skipped_images or 0) + wave_skipped_total
                run_row.fallback_cells = int(run_row.fallback_cells or 0) + wave_fallback_cells
                run_row.tagged_images = int(
                    await session.scalar(
                        select(func.count()).select_from(AttributeTagResult).where(
                            AttributeTagResult.tag_run_id == tag_run_id,
                            AttributeTagResult.status == "ok",
                        )
                    ) or 0
                )
                run_row.failed_images = int(
                    await session.scalar(
                        select(func.count()).select_from(AttributeTagResult).where(
                            AttributeTagResult.tag_run_id == tag_run_id,
                            AttributeTagResult.status == "failed",
                        )
                    ) or 0
                )
                await session.execute(
                    update(BackgroundJob).where(BackgroundJob.id == job_id).values(done_items=done_count)
                )
                await session.commit()

            elapsed = time.monotonic() - start_time
            last_it = wave[-1][0][-1]
            await broadcaster.emit(job_id, {
                "type": "progress",
                "job_id": job_id,
                "job_type": JOB_TYPE,
                "dataset_id": dataset_id,
                "status": "running",
                "done": done_count,
                "total": total,
                "percent": round(done_count / max(total, 1) * 100, 1),
                "current_item": last_it["filename"],
                "image_id": last_it["id"],
                "message": f"Tagging attributes ({resolved_arm}): {done_count}/{total}",
                "throughput_ips": round(done_count / elapsed, 2) if elapsed > 0 else 0,
            })

            if paused_reason is not None or wave_fatal:
                break
    finally:
        await client.close()

    # Finalize run status & job result_data before honoring cancellation.
    cancelled = job_queue.cancel_requested(job_id)
    interrupted = job_queue.interrupted_by_stop(job_id)
    final_run_status = "completed"
    async with AsyncSessionLocal() as session:
        run_row = await session.get(AttributeTagRun, tag_run_id)
        if run_row is not None:
            if interrupted:
                run_row.status = "paused_error"
                run_row.error = "Interrupted by server shutdown or restart. Resume to continue."
            elif cancelled:
                run_row.status = "cancelled"
                run_row.error = None
            elif paused_reason == "budget":
                run_row.status = "paused_budget"
                run_row.error = (halt_reason or "Paused on token budget.")[:500]
            elif paused_reason == "error":
                run_row.status = "paused_error"
                run_row.error = (halt_reason or "Paused due to repeated errors.")[:500]
            elif halt_reason is not None:
                run_row.status = "paused_error"
                run_row.error = halt_reason[:500]
            else:
                run_row.status = "calibration_ready" if run_row.mode == "calibration" else "completed"
                run_row.error = None
            final_run_status = run_row.status

        job_row = await session.get(BackgroundJob, job_id)
        if job_row is not None:
            job_row.result_data = {
                "tag_run_id": tag_run_id,
                "run_status": final_run_status,
                "resolved_batch_mode": resolved_arm,
                "effective_image_px": effective_px,
                "tagged": tagged_this_job,
                "failed_count": failed_this_job,
                "skipped": skipped_this_job,
                "fallback_cells": fallback_this_job,
                "calls": caller.calls,
                "rate_limited": caller.rate_limited_events,
                "tokens_in": caller.tokens_in,
                "tokens_out": caller.tokens_out,
                "tokens_cached": caller.tokens_cached,
                "paused_reason": paused_reason,
                "failed": failed_details,
            }
        await session.commit()

    if cancelled:
        job_queue.raise_if_cancelled(job_id)
    if paused_reason == "error" or (halt_reason is not None and paused_reason != "budget"):
        raise RuntimeError(halt_reason or "Attribute tagging paused due to errors.")


# ── Calibration review, click-to-correct & disagreement matrix ─────────────────


def compute_disagreement_matrix(
    axes_snapshot: Sequence[dict[str, Any]],
    results: Sequence[dict[str, Any]],
) -> dict[str, Any]:
    """Pure computation of per-axis agreement and confusion/error counts across all
    calibration results where `human_corrected` is populated."""
    reviewed = []
    for r in results:
        hc = _public_attr_map(r.get("human_corrected"))
        pr = _public_attr_map(r.get("predicted"))
        if hc and pr:
            reviewed.append({"human_corrected": hc, "predicted": pr})

    per_axis: dict[str, dict[str, Any]] = {}
    total_checks = 0
    total_agreements = 0

    for ax in axes_snapshot:
        key = ax["key"]
        kind = ax["kind"]
        allowed = [v["key"] for v in (ax.get("allowed_values") or []) if isinstance(v, dict) and v.get("key")]
        if kind == "single":
            ax_reviewed = 0
            ax_agreed = 0
            confusion: dict[str, dict[str, int]] = defaultdict(lambda: defaultdict(int))
            for r in reviewed:
                h_val = r["human_corrected"].get(key)
                p_val = r["predicted"].get(key)
                if not isinstance(h_val, str) or not isinstance(p_val, str):
                    continue
                ax_reviewed += 1
                total_checks += 1
                confusion[h_val][p_val] += 1
                if h_val == p_val:
                    ax_agreed += 1
                    total_agreements += 1
            per_axis[key] = {
                "kind": kind,
                "reviewed": ax_reviewed,
                "agreed": ax_agreed,
                "agreement_rate": round(ax_agreed / ax_reviewed, 4) if ax_reviewed else None,
                "allowed_keys": allowed,
                "confusion": {hk: dict(pdict) for hk, pdict in confusion.items()},
                "per_value": {},
            }
        else:
            ax_reviewed = 0
            ax_exact = 0
            per_val: dict[str, dict[str, int]] = {vk: {"tp": 0, "fp": 0, "fn": 0} for vk in allowed}
            for r in reviewed:
                h_val = r["human_corrected"].get(key)
                p_val = r["predicted"].get(key)
                if not isinstance(h_val, list) or not isinstance(p_val, list):
                    continue
                hs, ps = set(h_val), set(p_val)
                ax_reviewed += 1
                total_checks += 1
                if hs == ps:
                    ax_exact += 1
                    total_agreements += 1
                for vk in allowed:
                    in_h = vk in hs
                    in_p = vk in ps
                    if in_h and in_p:
                        per_val[vk]["tp"] += 1
                    elif in_p and not in_h:
                        per_val[vk]["fp"] += 1
                    elif in_h and not in_p:
                        per_val[vk]["fn"] += 1
            per_axis[key] = {
                "kind": kind,
                "reviewed": ax_reviewed,
                "agreed": ax_exact,
                "agreement_rate": round(ax_exact / ax_reviewed, 4) if ax_reviewed else None,
                "allowed_keys": allowed,
                "confusion": {},
                "per_value": per_val,
            }

    return {
        "total_results": len(results),
        "reviewed_count": len(reviewed),
        "overall_agreement_rate": round(total_agreements / total_checks, 4) if total_checks else None,
        "per_axis": per_axis,
    }


def _validate_corrections(
    axes_snapshot: Sequence[dict[str, Any]],
    corrections: dict[str, Any],
) -> dict[str, Any]:
    """Validate click-to-correct values strictly against the run's frozen axes snapshot."""
    if not isinstance(corrections, dict) or not corrections:
        raise ValueError("corrections must be a non-empty object")
    by_key = {ax["key"]: ax for ax in axes_snapshot}
    clean: dict[str, Any] = {}
    for ax_key, raw_val in corrections.items():
        ax = by_key.get(ax_key)
        if ax is None:
            raise ValueError(f"Unknown attribute axis {ax_key!r} for this tag run")
        allowed = {
            v["key"] for v in (ax.get("allowed_values") or []) if isinstance(v, dict) and v.get("key")
        }
        if ax["kind"] == "single":
            if not isinstance(raw_val, str) or raw_val not in allowed:
                raise ValueError(f"Invalid value {raw_val!r} for single axis {ax_key!r}")
            clean[ax_key] = raw_val
        else:
            if not isinstance(raw_val, list):
                raise ValueError(f"Multi axis {ax_key!r} expects a list of value keys")
            bad = [v for v in raw_val if not isinstance(v, str) or v not in allowed]
            if bad:
                raise ValueError(f"Invalid value(s) for multi axis {ax_key!r}: {', '.join(map(str, bad))}")
            clean[ax_key] = sorted(dict.fromkeys(raw_val))
    return clean


async def get_calibration_review(
    db: AsyncSession,
    dataset_id: str,
    run_id: str,
) -> dict[str, Any]:
    run = await get_run(db, dataset_id, run_id)
    rows = (
        await db.execute(
            select(AttributeTagResult, Image.filename)
            .outerjoin(
                Image,
                and_(Image.id == AttributeTagResult.image_id, Image.dataset_id == dataset_id),
            )
            .where(AttributeTagResult.tag_run_id == run.id)
            .order_by(AttributeTagResult.updated_at, AttributeTagResult.image_id)
        )
    ).all()

    items: list[dict[str, Any]] = []
    for res, filename in rows:
        items.append({
            "image_id": res.image_id,
            "filename": filename or "",
            "status": res.status,
            "predicted": _public_attr_map(res.predicted),
            "human_corrected": _public_attr_map(res.human_corrected),
            "uncertain": bool(res.uncertain),
            "used_fallback": bool(res.used_fallback),
            "error": res.error,
            "updated_at": res.updated_at,
        })

    matrix = compute_disagreement_matrix(run.axes_snapshot or [], items)
    return {
        "run_id": run.id,
        "dataset_id": run.dataset_id,
        "status": run.status,
        "axes_snapshot": run.axes_snapshot or [],
        "items": items,
        "disagreement": matrix,
    }


async def record_calibration_corrections(
    db: AsyncSession,
    dataset_id: str,
    run_id: str,
    *,
    image_id: str,
    corrections: dict[str, Any],
    apply_to_image: bool = True,
) -> dict[str, Any]:
    """Record human calibration corrections for one image, optionally promoting them to
    authoritative `source="manual"` `ImageAttribute` rows, and return the refreshed review."""
    run = await get_run(db, dataset_id, run_id)
    res = await db.get(AttributeTagResult, (run.id, image_id))
    if res is None:
        raise HTTPException(404, "Image result not found in this tag run")

    axes_snap = list(run.axes_snapshot or [])
    try:
        clean = _validate_corrections(axes_snap, corrections)
    except ValueError as exc:
        raise HTTPException(400, str(exc)) from exc

    img_row = (
        await db.execute(
            select(Image.id, Image.pixel_tag).where(
                Image.id == image_id, Image.dataset_id == dataset_id
            )
        )
    ).one_or_none()

    merged = dict(res.human_corrected or {})
    merged.update(clean)
    if apply_to_image and img_row is not None:
        merged[_PIXEL_TAG_META_KEY] = img_row.pixel_tag
    res.human_corrected = merged
    res.updated_at = _now()

    if apply_to_image and img_row is not None:
        snap_by_key = {ax["key"]: ax for ax in axes_snap}
        live_axes = {a.id: a for a in await attribute_service.list_axes(db, dataset_id)}
        for ax_key, val in clean.items():
            ax_snap = snap_by_key[ax_key]
            live_ax = live_axes.get(ax_snap["id"])
            if live_ax is None:
                continue
            vals = [val] if ax_snap["kind"] == "single" else list(val)
            allowed_live = {
                v["key"] for v in (live_ax.allowed_values or []) if isinstance(v, dict) and v.get("key")
            }
            if any(v not in allowed_live for v in vals):
                continue
            await attribute_service.assign_attributes(
                db,
                dataset_id,
                [image_id],
                axis_id=live_ax.id,
                set_values=vals,
            )

    await db.commit()
    return await get_calibration_review(db, dataset_id, run_id)


# ── Run listing, lookup & deletion ─────────────────────────────────────────────


async def get_run(db: AsyncSession, dataset_id: str, run_id: str) -> AttributeTagRun:
    run = await db.get(AttributeTagRun, run_id)
    if run is None or run.dataset_id != dataset_id:
        raise HTTPException(404, "Attribute tag run not found")
    return run


async def run_out(db: AsyncSession, run: AttributeTagRun) -> dict[str, Any]:
    return (await runs_out(db, [run]))[0]


async def runs_out(db: AsyncSession, runs: Sequence[AttributeTagRun]) -> list[dict[str, Any]]:
    if not runs:
        return []
    run_ids = [r.id for r in runs]
    active_ids = await _in_flight_run_ids(db, run_ids)
    reviewed_counts = dict(
        (
            await db.execute(
                select(AttributeTagResult.tag_run_id, func.count())
                .where(
                    AttributeTagResult.tag_run_id.in_(run_ids),
                    AttributeTagResult.human_corrected.is_not(None),
                    AttributeTagResult.predicted.is_not(None),
                )
                .group_by(AttributeTagResult.tag_run_id)
            )
        ).all()
    )
    last_job_ids = [r.last_job_id for r in runs if r.last_job_id]
    last_job_cfgs: dict[str, dict[str, Any]] = {}
    if last_job_ids:
        for jid, jcfg in (
            await db.execute(
                select(BackgroundJob.id, BackgroundJob.config).where(
                    BackgroundJob.id.in_(last_job_ids)
                )
            )
        ).all():
            if isinstance(jcfg, dict):
                last_job_cfgs[jid] = jcfg
    out: list[dict[str, Any]] = []
    for r in runs:
        jcfg = last_job_cfgs.get(r.last_job_id or "", {})
        out.append({
            "id": r.id,
            "dataset_id": r.dataset_id,
            "status": r.status,
            "mode": r.mode,
            "provider_id": r.provider_id,
            "model": r.model,
            "batch_mode": r.batch_mode,
            "axes_snapshot": r.axes_snapshot or [],
            "overwrite_manual": bool(r.overwrite_manual),
            "overwrite_fresh": bool(r.overwrite_fresh),
            "include_uncertain": bool(jcfg.get("include_uncertain", False)),
            "image_px": _parse_config_image_px(jcfg),
            "calibration_size": int(r.calibration_size),
            "max_tokens_budget": r.max_tokens_budget,
            "last_job_id": r.last_job_id,
            "running": r.id in active_ids,
            "total_images": int(r.total_images or 0),
            "tagged_images": int(r.tagged_images or 0),
            "failed_images": int(r.failed_images or 0),
            "skipped_images": int(r.skipped_images or 0),
            "fallback_cells": int(r.fallback_cells or 0),
            "reviewed_count": int(reviewed_counts.get(r.id, 0)),
            "tokens_in": int(r.tokens_in or 0),
            "tokens_out": int(r.tokens_out or 0),
            "tokens_cached": int(r.tokens_cached or 0),
            "error": r.error,
            "created_at": r.created_at,
            "updated_at": r.updated_at,
        })
    return out


async def list_runs(db: AsyncSession, dataset_id: str, *, limit: int = 20) -> list[dict[str, Any]]:
    await _require_dataset(db, dataset_id)
    runs = list(
        (
            await db.execute(
                select(AttributeTagRun)
                .where(AttributeTagRun.dataset_id == dataset_id)
                .order_by(AttributeTagRun.created_at.desc())
                .limit(limit)
            )
        ).scalars().all()
    )
    return await runs_out(db, runs)


async def delete_run(db: AsyncSession, dataset_id: str, run_id: str) -> None:
    run = await get_run(db, dataset_id, run_id)
    if await _in_flight(db, run.id):
        raise HTTPException(409, "This tag run is still running. Stop it first.")
    await db.execute(delete(AttributeTagResult).where(AttributeTagResult.tag_run_id == run.id))
    await db.delete(run)
    await db.commit()
