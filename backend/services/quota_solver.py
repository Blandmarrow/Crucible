"""Pure-Python + NumPy multi-axis MRV quota solver (M13 Phase 3 PR 3).

Selects a balanced, deduplicated, visually diverse subset of images satisfying per-(axis, value)
min/max quotas and optional axis-balance targets:

- **Zero `scipy`:** pure Python + NumPy so the full solver runs on torch-free CI installs
  using contiguous BLAS matrix-vector products.
- **Reuses shipped primitives:** `make_set_service._eval_spec_ids` for optional scope
  filtering, `make_set_service._midrank_percentiles` for quality ranking, and
  `near_duplicate_service.compute_near_duplicates_sync` for CLIP near-duplicate grouping.
- **Joint dedupe + deficit satisfaction:** supply is measured in distinct `dup_group_id`s,
  and picking one image immediately blocks all other members of its `dup_group_id` so near-
  duplicates never consume scarce quota slots or double-count supply.
- **MRV (Minimum Remaining Values) + vectorized incremental FPS diversity:** satisfies
  hard `min_count` deficits from the scarcest constraint (smallest slack `supply - deficit`)
  upward, rewarding candidates that jointly satisfy multiple active deficits and spread
  across CLIP embedding space via incremental max-cosine tracking (`np.maximum`).
- **Immutable `ChatImageSet(kind="quota_set")` + child-set backfill:** stores selected
  images as `part="keep"` and ranked unused-group backups as `part="runner_up"`. Dropping
  audited images creates a **new** child `ChatImageSet` referencing `parent_set_id`, never
  mutating earlier sets so chat `[[filter:N]]` links stay immutable.

No router imports (`test_router_import_guard.py`). See `docs/dev/attributes.md`.
"""
from __future__ import annotations

import asyncio
from collections import deque
from dataclasses import dataclass
import hashlib
import math
import time
from typing import Any

import numpy as np
from pydantic import ValidationError
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.models import AttributeAxis, ChatImageSetMember, Image, ImageAttribute
from backend.schemas.health import SCORE_FIELDS, FilterSpec
from backend.services import (
    attribute_service,
    image_set_service,
    make_set_service,
    near_duplicate_service,
)
from backend.services.gate_flags import is_under_rejects
from backend.utils import chunked

__all__ = [
    "DEFAULT_DEDUPE_SIMILARITY",
    "DEFAULT_DIVERSITY_WEIGHT",
    "DEFAULT_RANK_BY",
    "MAX_CONSTRAINTS",
    "MAX_TARGET_TOTAL",
    "QuotaConstraint",
    "QuotaConstraintReport",
    "QuotaSolveResult",
    "backfill_quota_set",
    "solve_and_save_quota_set",
    "solve_quota_sync",
]

DEFAULT_DEDUPE_SIMILARITY = near_duplicate_service.DEFAULT_SIMILARITY_MIN
DEFAULT_DIVERSITY_WEIGHT = 0.35
DEFAULT_RANK_BY: tuple[tuple[str, str], ...] = (
    ("aesthetic_score", "desc"),
    ("blur_score", "desc"),
)
MAX_CONSTRAINTS = 64
MAX_TARGET_TOTAL = 100_000
_MISSING_SCORE_FALLBACK = 0.25
_DEFAULT_RUNNER_UP_CAP = 2_000


@dataclass(frozen=True)
class QuotaConstraint:
    axis: str
    value: str
    min_count: int = 0
    max_count: int | None = None


@dataclass(frozen=True)
class QuotaConstraintReport:
    axis: str
    value: str
    min_count: int
    max_count: int | None
    supply_groups: int
    selected_count: int
    met: bool
    shortfall: int


@dataclass(frozen=True)
class QuotaSolveResult:
    selected_ids: tuple[str, ...]
    selected_scores: tuple[float, ...]
    selected_groups: tuple[int, ...]
    runner_up_ids: tuple[str, ...]
    runner_up_scores: tuple[float, ...]
    runner_up_groups: tuple[int, ...]
    target_total: int
    candidate_count: int
    unique_group_count: int
    dedupe_groups_collapsed: int
    missing_vector_count: int
    missing_score_count: int
    mixed_aesthetic_models: tuple[str, ...]
    constraint_reports: tuple[QuotaConstraintReport, ...]
    balance_summary: dict[str, dict[str, int]]
    elapsed_ms: float
    set_id: str | None = None
    parent_set_id: str | None = None
    dropped_count: int = 0
    error: str | None = None
    stale_candidate_count: int = 0
    stale_selected_count: int = 0


def _round_pct(target_total: int, pct: float) -> int:
    return max(0, min(target_total, int(math.floor(target_total * pct / 100.0 + 0.5))))


def _tie_break_noise(seed: str, image_ids: list[str]) -> np.ndarray:
    """Tiny deterministic per-image tie-breaker in `[0, 1e-5)` so runs are repeatable."""
    n = len(image_ids)
    out = np.empty(n, dtype=np.float32)
    for i, iid in enumerate(image_ids):
        digest = hashlib.sha1(f"{seed}:{iid}".encode()).digest()
        val = int.from_bytes(digest[:4], "big") / float(0xFFFFFFFF)
        out[i] = np.float32(val * 1e-5)
    return out


def _normalize_constraints(
    raw_constraints: list[dict[str, Any]],
    axes_by_key: dict[str, AttributeAxis],
    target_total: int,
) -> list[QuotaConstraint]:
    if len(raw_constraints) > MAX_CONSTRAINTS:
        raise ValueError(f"At most {MAX_CONSTRAINTS} quota constraints are allowed")
    seen: set[tuple[str, str]] = set()
    parsed: list[dict[str, Any]] = []

    for idx, entry in enumerate(raw_constraints):
        axis_key = str(entry.get("axis") or "").strip().lower()
        val_key = str(entry.get("value") or "").strip().lower()
        axis = axes_by_key.get(axis_key)
        if axis is None:
            raise ValueError(f"Constraint #{idx + 1}: unknown attribute axis {axis_key!r}")
        allowed = {str(v.get("key") or "") for v in (axis.allowed_values or []) if isinstance(v, dict)}
        if val_key not in allowed:
            raise ValueError(
                f"Constraint #{idx + 1}: unknown value {val_key!r} for axis {axis_key!r}"
            )
        pair = (axis_key, val_key)
        if pair in seen:
            raise ValueError(f"Duplicate quota constraint for {axis_key}={val_key}")
        seen.add(pair)

        min_c: int | None = entry.get("min_count")
        max_c: int | None = entry.get("max_count")
        min_pct = entry.get("min_percent")
        max_pct = entry.get("max_percent")
        if min_c is not None:
            min_c = int(min_c)
            if min_c < 0:
                raise ValueError(f"Constraint {axis_key}={val_key}: min_count must be >= 0")
        if max_c is not None:
            max_c = int(max_c)
            if max_c < 0:
                raise ValueError(f"Constraint {axis_key}={val_key}: max_count must be >= 0")
        min_pct_f: float | None = None
        if min_pct is not None:
            p = float(min_pct)
            if not math.isfinite(p) or p < 0.0 or p > 100.0:
                raise ValueError(f"Constraint {axis_key}={val_key}: min_percent must be in [0, 100]")
            min_pct_f = p
        if max_pct is not None:
            p = float(max_pct)
            if not math.isfinite(p) or p < 0.0 or p > 100.0:
                raise ValueError(f"Constraint {axis_key}={val_key}: max_percent must be in [0, 100]")
            pc = _round_pct(target_total, p)
            max_c = pc if max_c is None else min(max_c, pc)

        parsed.append({
            "axis": axis_key,
            "kind": axis.kind,
            "value": val_key,
            "min_c": min_c,
            "min_pct": min_pct_f,
            "max_c": max_c,
            "eff_min": 0,
        })

    # Apportion `min_percent` on each `single`-choice axis using largest-remainder (Hamilton)
    # rounding so e.g. 50% + 50% on target_total=5 gives 3 + 2 instead of 3 + 3.
    single_by_axis: dict[str, list[int]] = {}
    for pos, item in enumerate(parsed):
        if item["kind"] == "single":
            single_by_axis.setdefault(item["axis"], []).append(pos)
        else:
            min_c = item["min_c"]
            if item["min_pct"] is not None:
                pc = _round_pct(target_total, item["min_pct"])
                min_c = pc if min_c is None else max(min_c, pc)
            item["eff_min"] = min_c if min_c is not None else 0

    for ax_key, positions in single_by_axis.items():
        exact_vals: list[float] = []
        floors: list[int] = []
        rems: list[float] = []
        for pos in positions:
            item = parsed[pos]
            base_c = item["min_c"] if item["min_c"] is not None else 0
            if item["min_pct"] is not None:
                exact_pct = target_total * item["min_pct"] / 100.0
                exact_v = max(float(base_c), exact_pct)
                fl = max(base_c, int(math.floor(exact_pct + 1e-12)))
                rem = max(0.0, exact_v - float(fl))
            else:
                exact_v = float(base_c)
                fl = base_c
                rem = 0.0
            exact_vals.append(exact_v)
            floors.append(fl)
            rems.append(rem)

        exact_sum = sum(exact_vals)
        if exact_sum > float(target_total) + 1e-9:
            raise ValueError(
                f"Sum of minimum quotas on single-valued axis {ax_key!r} ({exact_sum:.4g}) "
                f"exceeds target_total ({target_total})"
            )
        desired_total = min(target_total, int(math.floor(exact_sum + 0.5)))
        leftover = max(0, desired_total - sum(floors))
        if leftover > 0:
            order = sorted(
                (i for i, r in enumerate(rems) if r > 1e-12),
                key=lambda i: (-rems[i], i),
            )
            for i in order[:leftover]:
                floors[i] += 1

        for pos, eff_min in zip(positions, floors, strict=True):
            parsed[pos]["eff_min"] = eff_min

    out: list[QuotaConstraint] = []
    single_axis_mins: dict[str, int] = {}
    for item in parsed:
        axis_key = item["axis"]
        val_key = item["value"]
        eff_min = int(item["eff_min"])
        max_c = item["max_c"]
        if max_c is not None and eff_min > max_c:
            raise ValueError(
                f"Constraint {axis_key}={val_key}: min ({eff_min}) exceeds max ({max_c})"
            )
        if eff_min > target_total:
            raise ValueError(
                f"Constraint {axis_key}={val_key}: min ({eff_min}) exceeds target_total ({target_total})"
            )
        if item["kind"] == "single":
            single_axis_mins[axis_key] = single_axis_mins.get(axis_key, 0) + eff_min
        out.append(QuotaConstraint(axis=axis_key, value=val_key, min_count=eff_min, max_count=max_c))

    for ax_key, total_min in single_axis_mins.items():
        if total_min > target_total:
            raise ValueError(
                f"Sum of minimum counts on single-valued axis {ax_key!r} ({total_min}) "
                f"exceeds target_total ({target_total})"
            )
    return out


def _normalize_rank_by(rank_by: list[tuple[str, str]] | None) -> list[tuple[str, str]]:
    if rank_by is None:
        return list(DEFAULT_RANK_BY)
    if len(rank_by) > make_set_service.MAX_RANK_TERMS:
        raise ValueError(f"At most {make_set_service.MAX_RANK_TERMS} rank_by entries are allowed")
    seen: set[str] = set()
    out: list[tuple[str, str]] = []
    for field, direction in rank_by:
        if field not in SCORE_FIELDS:
            raise ValueError(f"Unknown rank_by score field: {field!r}")
        if direction not in make_set_service.RANK_DIRECTIONS:
            raise ValueError(f"Invalid rank_by direction: {direction!r}")
        if field in seen:
            raise ValueError(f"Duplicate rank_by field: {field!r}")
        seen.add(field)
        out.append((field, direction))
    return out


def _compute_quality_scores(
    image_ids: list[str],
    score_columns: dict[str, list[float | None]],
    rank_by: list[tuple[str, str]],
) -> tuple[np.ndarray, int]:
    """Compute `[0, 1]` combined quality scores using `make_set_service._midrank_percentiles`.

    Images missing a requested score receive `_MISSING_SCORE_FALLBACK` for that term rather
    than being dropped, so unscored images remain eligible for scarce buckets while still
    ranking below high-scoring scored images.
    """
    n = len(image_ids)
    if n == 0:
        return np.empty(0, dtype=np.float32), 0
    if not rank_by:
        return np.full(n, 0.5, dtype=np.float32), 0

    acc = np.zeros(n, dtype=np.float64)
    missing_any = np.zeros(n, dtype=bool)
    id_to_idx = {iid: i for i, iid in enumerate(image_ids)}

    for field, direction in rank_by:
        vals = score_columns.get(field) or [None] * n
        present = [(image_ids[i], float(v)) for i, v in enumerate(vals) if v is not None]
        if not present:
            acc += 0.5
            missing_any |= True
            continue
        pcts = make_set_service._midrank_percentiles(present, descending=(direction == "desc"))
        term = np.full(n, _MISSING_SCORE_FALLBACK, dtype=np.float64)
        for iid, pct in pcts.items():
            term[id_to_idx[iid]] = pct
        for i, v in enumerate(vals):
            if v is None:
                missing_any[i] = True
        acc += term

    return (acc / float(len(rank_by))).astype(np.float32), int(missing_any.sum())


def solve_quota_sync(
    *,
    image_ids: list[str],
    quality_scores: np.ndarray,
    dup_groups: np.ndarray,
    attr_memberships: dict[tuple[str, str], list[int]],
    constraints: list[QuotaConstraint],
    balance_buckets: list[tuple[str, str, list[int], float]],
    target_total: int,
    vectors: np.ndarray | None = None,
    has_vec: np.ndarray | None = None,
    diversity_weight: float = DEFAULT_DIVERSITY_WEIGHT,
    runner_up_limit: int = _DEFAULT_RUNNER_UP_CAP,
    preselected_indices: list[int] | None = None,
    seed: str = "",
) -> dict[str, Any]:
    """Pure-NumPy MRV + incremental FPS quota solver.

    - `image_ids`: length `N` candidate list.
    - `quality_scores`: float32 `(N,)` in `[0, 1]`.
    - `dup_groups`: int32 `(N,)` group id (`<= 1` pick allowed per group).
    - `attr_memberships`: `{(axis_key, value_key): [candidate_indices]}`.
    - `constraints`: hard `min_count` / `max_count` rules.
    - `balance_buckets`: `[(axis_key, value_key, [candidate_indices], target_share_count)]`
      providing soft even-share balance across requested `balance_axes`.
    - `preselected_indices`: indices already kept (used by immutable child-set backfill so
      new picks fill only the remaining deficits and respect already-kept `dup_groups`).
    """
    t0 = time.perf_counter()
    n = len(image_ids)
    num_c = len(constraints)
    if n == 0 or target_total <= 0:
        reports = tuple(
            QuotaConstraintReport(
                axis=c.axis,
                value=c.value,
                min_count=c.min_count,
                max_count=c.max_count,
                supply_groups=0,
                selected_count=0,
                met=(c.min_count == 0),
                shortfall=c.min_count,
            )
            for c in constraints
        )
        return {
            "selected_indices": [],
            "selected_scores": [],
            "runner_up_indices": [],
            "runner_up_scores": [],
            "constraint_reports": reports,
            "unique_group_count": 0,
            "elapsed_ms": (time.perf_counter() - t0) * 1000.0,
        }

    # Build group -> member index lookup for O(group_size) blocking on each pick.
    group_to_members: dict[int, list[int]] = {}
    for idx in range(n):
        g = int(dup_groups[idx])
        group_to_members.setdefault(g, []).append(idx)
    unique_group_count = len(group_to_members)
    has_multi_dup = unique_group_count < n

    # Constraint membership arrays + reverse map candidate -> constraints.
    c_members: list[np.ndarray] = []
    c_supply_groups: list[int] = []
    cand_to_constraints: list[list[int]] = [[] for _ in range(n)]
    for ci, c in enumerate(constraints):
        idxs = attr_memberships.get((c.axis, c.value), [])
        arr = np.asarray(idxs, dtype=np.int32)
        c_members.append(arr)
        if arr.size == 0:
            c_supply_groups.append(0)
        elif has_multi_dup:
            c_supply_groups.append(int(np.unique(dup_groups[arr]).size))
        else:
            c_supply_groups.append(int(arr.size))
        for i in idxs:
            cand_to_constraints[i].append(ci)

    # Soft balance buckets (`balance_axes`) with largest-remainder integer targets per axis,
    # clamped by any hard `max_count` constraint on the same `(axis, value)`.
    num_b = len(balance_buckets)
    b_int_targets = np.zeros(num_b, dtype=np.int32)
    if num_b:
        max_by_pair: dict[tuple[str, str], int] = {}
        for c in constraints:
            if c.max_count is not None:
                pair = (c.axis, c.value)
                prev = max_by_pair.get(pair)
                max_by_pair[pair] = c.max_count if prev is None else min(prev, c.max_count)
        by_axis: dict[str, list[int]] = {}
        for bi, (ax_key, _, _, _) in enumerate(balance_buckets):
            by_axis.setdefault(ax_key, []).append(bi)
        for ax_key, bis in by_axis.items():
            raw_vals = [max(0.0, float(balance_buckets[bi][3])) for bi in bis]
            floors = [int(math.floor(v + 1e-12)) for v in raw_vals]
            rems = [max(0.0, v - float(fl)) for v, fl in zip(raw_vals, floors, strict=True)]
            desired = min(target_total, int(math.floor(sum(raw_vals) + 0.5)))
            leftover = max(0, desired - sum(floors))
            if leftover > 0:
                order = sorted(
                    (pos for pos, r in enumerate(rems) if r > 1e-12),
                    key=lambda pos: (-rems[pos], bis[pos]),
                )
                for pos in order[:leftover]:
                    floors[pos] += 1
            for bi, tgt in zip(bis, floors, strict=True):
                mc = max_by_pair.get((ax_key, balance_buckets[bi][1]))
                if mc is not None:
                    tgt = min(tgt, max(0, mc))
                b_int_targets[bi] = tgt

    b_counts = np.zeros(num_b, dtype=np.int32)
    b_members: list[np.ndarray] = [
        np.asarray(b[2], dtype=np.int32) for b in balance_buckets
    ]
    cand_to_balance: list[list[int]] = [[] for _ in range(n)]
    for bi, (_, _, idxs, _) in enumerate(balance_buckets):
        for i in idxs:
            cand_to_balance[i].append(bi)

    available = np.ones(n, dtype=bool)
    zero_capped = np.zeros(n, dtype=bool)
    counts = np.zeros(num_c, dtype=np.int32)
    min_counts = np.asarray([c.min_count for c in constraints], dtype=np.int32)
    max_counts = [c.max_count for c in constraints]

    # Immediately block candidates belonging to any constraint with `max_count <= 0`, and
    # precompute membership masks for positive-cap constraints used by cap-aware MRV.
    capped_cs: list[int] = []
    in_cap_mask: dict[int, np.ndarray] = {}
    for ci, mc in enumerate(max_counts):
        if mc is not None and mc <= 0:
            if c_members[ci].size:
                available[c_members[ci]] = False
                zero_capped[c_members[ci]] = True
        elif mc is not None and mc > 0:
            capped_cs.append(ci)
            mask = np.zeros(n, dtype=bool)
            if c_members[ci].size:
                mask[c_members[ci]] = True
            in_cap_mask[ci] = mask

    use_fps = (
        diversity_weight > 0.0
        and vectors is not None
        and has_vec is not None
        and bool(has_vec.any())
    )
    w_div = float(np.clip(diversity_weight, 0.0, 1.0)) if use_fps else 0.0
    w_qual = 1.0 - w_div
    max_sim = np.full(n, -1.0, dtype=np.float32)
    tie_noise = _tie_break_noise(seed, image_ids)
    # Contiguous float32 copy for fast BLAS dot products.
    vec_mat = np.ascontiguousarray(vectors, dtype=np.float32) if use_fps and vectors is not None else None
    has_vec_arr = has_vec if (use_fps and has_vec is not None) else None

    selected: list[int] = []
    selected_scores: list[float] = []
    selected_group_set: set[int] = set()
    sel_vec_count = 0

    def _commit(idx: int, score_val: float) -> None:
        nonlocal sel_vec_count
        selected.append(idx)
        selected_scores.append(float(score_val))
        g = int(dup_groups[idx])
        selected_group_set.add(g)
        for m in group_to_members[g]:
            available[m] = False
        for ci in cand_to_constraints[idx]:
            counts[ci] += 1
            mc = max_counts[ci]
            if mc is not None and counts[ci] >= mc and c_members[ci].size:
                available[c_members[ci]] = False
        for bi in cand_to_balance[idx]:
            b_counts[bi] += 1
        if use_fps and vec_mat is not None and has_vec_arr is not None and has_vec_arr[idx]:
            sel_vec_count += 1
            sims = vec_mat @ vec_mat[idx]
            np.maximum(max_sim, sims, out=max_sim)

    # Apply preselected indices unconditionally first (immutable backfill keeps surviving
    # parents even if a survivor was re-tagged into a zero-capped or saturated bucket).
    preselected_set: set[int] = set()
    if preselected_indices:
        for idx in preselected_indices:
            if 0 <= idx < n and idx not in preselected_set:
                preselected_set.add(idx)
                _commit(idx, float(quality_scores[idx]))

    pool_pos = np.full(n, -1, dtype=np.int32)

    def _score_pool(
        pool: np.ndarray,
        active_deficits: list[tuple[int, float]],
        cap_penalties: list[tuple[int, float, list[int]]] | None = None,
        skip_balance_idx: int | None = None,
    ) -> tuple[np.ndarray, np.ndarray]:
        """Compute `(total_score, base_quality_div_score)` for candidate indices `pool`."""
        q = quality_scores[pool]
        if use_fps and sel_vec_count > 0 and has_vec_arr is not None:
            div = np.full(pool.size, 0.5, dtype=np.float32)
            hv = has_vec_arr[pool]
            if hv.any():
                div[hv] = 1.0 - np.clip(max_sim[pool[hv]], 0.0, 1.0)
            base = (w_qual * q + w_div * div).astype(np.float32)
        else:
            base = q.astype(np.float32, copy=True)

        total = base + tie_noise[pool]

        need_b: np.ndarray | None = None
        pos_need: np.ndarray | None = None
        if num_b:
            b_t = b_int_targets.astype(np.float32)
            need_b = (b_t - b_counts.astype(np.float32)) / np.maximum(b_t, 1.0)
            if skip_balance_idx is not None:
                need_b[skip_balance_idx] = 0.0
            pos_need = np.flatnonzero(need_b > 0.0)

        if active_deficits or cap_penalties or (pos_need is not None and pos_need.size):
            # Map pool positions once into the preallocated scratch buffer for O(|pool|) accumulation.
            pool_pos[pool] = np.arange(pool.size, dtype=np.int32)
            try:
                # Joint deficit bonus: reward candidates that satisfy additional scarce deficits.
                if active_deficits:
                    for ci, weight in active_deficits:
                        pos = pool_pos[c_members[ci]]
                        pos = pos[pos >= 0]
                        if pos.size:
                            total[pos] += np.float32(weight)

                # Cross-axis cap pressure penalty: steer picks away from cap room needed by other
                # active deficits unless the candidate also satisfies one of those forcing deficits.
                if cap_penalties:
                    for cj, pen, exempt_cs in cap_penalties:
                        pos = pool_pos[c_members[cj]]
                        pos = pos[pos >= 0]
                        if not pos.size:
                            continue
                        if exempt_cs:
                            pen_mask = np.zeros(pool.size, dtype=bool)
                            pen_mask[pos] = True
                            for ck in exempt_cs:
                                epos = pool_pos[c_members[ck]]
                                epos = epos[epos >= 0]
                                if epos.size:
                                    pen_mask[epos] = False
                            if pen_mask.any():
                                total[pen_mask] -= np.float32(pen)
                        else:
                            total[pos] -= np.float32(pen)

                # Soft axis-balance bonus: nudge picks toward under-represented values on `balance_axes`.
                if pos_need is not None and pos_need.size and need_b is not None:
                    for bi in pos_need.tolist():
                        pos = pool_pos[b_members[bi]]
                        pos = pos[pos >= 0]
                        if pos.size:
                            total[pos] += np.float32(0.5 * float(need_b[bi]))
            finally:
                pool_pos[pool] = -1

        return total, base

    # Phase A: Cap-aware MRV scarcest-constraint greedy satisfaction of all hard `min_count` deficits.
    exhausted_c: set[int] = set()
    while len(selected) < target_total:
        active_raw: list[tuple[int, int, np.ndarray, int]] = []  # (ci, deficit, pool, avail_g)
        for ci in range(num_c):
            if ci in exhausted_c:
                continue
            deficit = int(min_counts[ci] - counts[ci])
            if deficit <= 0:
                continue
            arr = c_members[ci]
            pool = arr[available[arr]] if arr.size else arr
            if pool.size == 0:
                exhausted_c.add(ci)
                continue
            avail_g = int(np.unique(dup_groups[pool]).size) if has_multi_dup else int(pool.size)
            active_raw.append((ci, deficit, pool, avail_g))

        if not active_raw:
            break

        active_caps = [
            (cj, int(max_counts[cj] - counts[cj]))  # type: ignore[operator]
            for cj in capped_cs
            if max_counts[cj] is not None and counts[cj] < max_counts[cj]
        ]

        forced: dict[tuple[int, int], int] = {}
        outside_by: dict[tuple[int, int], int] = {}
        total_forced: dict[int, int] = {}
        if active_caps:
            for cj, _room in active_caps:
                cap_mask = in_cap_mask[cj]
                tf = 0
                for ci, deficit, pool, _avail_g in active_raw:
                    out_pool = pool[~cap_mask[pool]]
                    avail_out = (
                        int(np.unique(dup_groups[out_pool]).size)
                        if has_multi_dup
                        else int(out_pool.size)
                    )
                    f_val = max(0, deficit - avail_out)
                    forced[(ci, cj)] = f_val
                    outside_by[(ci, cj)] = avail_out
                    tf += f_val
                total_forced[cj] = tf

        best_c: int | None = None
        best_key: tuple[int, int, int, int] | None = None
        best_pool: np.ndarray | None = None
        active_eff: list[tuple[int, int, int]] = []  # (ci, deficit, eff_slack)

        for ci, deficit, pool, avail_g in active_raw:
            eff_avail = avail_g
            if active_caps:
                for cj, room in active_caps:
                    other_f = total_forced[cj] - forced[(ci, cj)]
                    avail_out = outside_by[(ci, cj)]
                    avail_in = avail_g - avail_out
                    eff_room = max(0, room - other_f)
                    cap_eff = avail_out + min(avail_in, eff_room)
                    if cap_eff < eff_avail:
                        eff_avail = cap_eff
            eff_slack = eff_avail - deficit
            active_eff.append((ci, deficit, eff_slack))
            key = (eff_slack, eff_avail, -deficit, ci)
            if best_key is None or key < best_key:
                best_key = key
                best_c = ci
                best_pool = pool

        if best_c is None or best_pool is None:
            break

        # Weight other active deficits inversely by effective slack so tight multi-axis
        # intersections get filled first without starving another scarce bucket.
        other_deficits: list[tuple[int, float]] = []
        for ci, _deficit, eff_slack in active_eff:
            if ci == best_c:
                continue
            slack_pos = max(1, eff_slack + 1)
            other_deficits.append((ci, 2.0 + 1.0 / float(slack_pos)))

        cap_penalties: list[tuple[int, float, list[int]]] = []
        if active_caps:
            for cj, room in active_caps:
                other_f = total_forced[cj] - forced[(best_c, cj)]
                if other_f <= 0:
                    continue
                exempt_cs = [
                    ck for ck, _, _, _ in active_raw if ck != best_c and forced[(ck, cj)] > 0
                ]
                if other_f >= room:
                    pen = 10.0 + float(other_f - room)
                else:
                    pen = 1.5 + 2.0 * (float(other_f) / float(room))
                cap_penalties.append((cj, pen, exempt_cs))

        scores_arr, base_arr = _score_pool(best_pool, other_deficits, cap_penalties=cap_penalties)
        winner_pos = int(np.argmax(scores_arr))
        _commit(int(best_pool[winner_pos]), float(base_arr[winner_pos]))

    # Phase A2: Bounded augmenting-swap repair pass if any hard `min_count` deficit remains.
    # Preserves `preselected_set`, `zero_capped`, `dup_groups`, `max_counts`, and `min_counts`.
    if num_c and any(counts[ci] < min_counts[ci] for ci in range(num_c)):
        cand_sigs: list[tuple[int, ...]] = [tuple(cand_to_constraints[i]) for i in range(n)]
        # Pre-group all non-zero-capped candidates by constraint signature, best quality first.
        sig_to_cands: dict[tuple[int, ...], list[int]] = {}
        rank_key = quality_scores.astype(np.float64) + tie_noise.astype(np.float64)
        for idx in range(n):
            if not zero_capped[idx]:
                sig_to_cands.setdefault(cand_sigs[idx], []).append(idx)
        for sig, idxs in sig_to_cands.items():
            idxs.sort(key=lambda i: -rank_key[i])

        def _pick_unused(sig: tuple[int, ...], extra_forbid_groups: set[int] | None = None) -> int | None:
            for idx in sig_to_cands.get(sig, ()):
                g = int(dup_groups[idx])
                if g in selected_group_set:
                    continue
                if extra_forbid_groups and g in extra_forbid_groups:
                    continue
                return idx
            return None

        def _apply_swap(remove_idxs: list[int], add_idxs: list[int]) -> None:
            for s in remove_idxs:
                pos = selected.index(s)
                selected.pop(pos)
                selected_scores.pop(pos)
                selected_group_set.remove(int(dup_groups[s]))
                for c_idx in cand_to_constraints[s]:
                    counts[c_idx] -= 1
                for b_idx in cand_to_balance[s]:
                    b_counts[b_idx] -= 1
            for x in add_idxs:
                selected.append(x)
                selected_scores.append(float(quality_scores[x]))
                selected_group_set.add(int(dup_groups[x]))
                for c_idx in cand_to_constraints[x]:
                    counts[c_idx] += 1
                for b_idx in cand_to_balance[x]:
                    b_counts[b_idx] += 1

        def _check_delta_valid(remove_sigs: list[tuple[int, ...]], add_sigs: list[tuple[int, ...]]) -> bool:
            delta: dict[int, int] = {}
            for sig in remove_sigs:
                for ck in sig:
                    delta[ck] = delta.get(ck, 0) - 1
            for sig in add_sigs:
                for ck in sig:
                    delta[ck] = delta.get(ck, 0) + 1
            for ck, d in delta.items():
                nc = int(counts[ck]) + d
                if d < 0 and nc < int(min_counts[ck]):
                    return False
                mc = max_counts[ck]
                if d > 0 and mc is not None and nc > mc:
                    return False
            return True

        def _materialize_move(
            rem_sigs_plan: list[tuple[int, ...]],
            add_sigs_plan: list[tuple[int, ...]],
            rem_by_sig: dict[tuple[int, ...], list[int]],
        ) -> tuple[list[int], list[int]] | None:
            rem_chosen: list[int] = []
            rem_used_count: dict[tuple[int, ...], int] = {}
            for sig in rem_sigs_plan:
                used = rem_used_count.get(sig, 0)
                cands = rem_by_sig.get(sig, ())
                if used >= len(cands):
                    return None
                rem_chosen.append(cands[used])
                rem_used_count[sig] = used + 1

            freed_groups = {int(dup_groups[s]) for s in rem_chosen}
            used_add_groups: set[int] = set()
            add_chosen: list[int] = []
            for sig in add_sigs_plan:
                picked: int | None = None
                for idx in sig_to_cands.get(sig, ()):
                    g = int(dup_groups[idx])
                    if g in used_add_groups:
                        continue
                    if g in selected_group_set and g not in freed_groups:
                        continue
                    picked = idx
                    break
                if picked is None:
                    return None
                add_chosen.append(picked)
                used_add_groups.add(int(dup_groups[picked]))
            return rem_chosen, add_chosen

        def _try_repair_one(ci: int) -> bool:
            # Build removable selected map by signature (lowest quality first to drop).
            rem_by_sig: dict[tuple[int, ...], list[int]] = {}
            for s in selected:
                if s in preselected_set:
                    continue
                rem_by_sig.setdefault(cand_sigs[s], []).append(s)
            for idxs in rem_by_sig.values():
                idxs.sort(key=lambda i: rank_key[i])

            # Same-group 1-for-1 swap if near-duplicates carry different attribute tags.
            if has_multi_dup:
                for s in selected:
                    if s in preselected_set:
                        continue
                    s_sig = cand_sigs[s]
                    if ci in s_sig:
                        continue
                    for x in group_to_members[int(dup_groups[s])]:
                        if x == s or zero_capped[x]:
                            continue
                        x_sig = cand_sigs[x]
                        if ci in x_sig and _check_delta_valid([s_sig], [x_sig]):
                            _apply_swap([s], [x])
                            return True

            # Active unused signatures containing `ci` (capped at 48 for bounded worst-case).
            x_sigs_all: list[tuple[tuple[int, ...], int]] = []
            for sig in sig_to_cands:
                if ci not in sig:
                    continue
                x = _pick_unused(sig)
                if x is not None:
                    x_sigs_all.append((sig, x))
            x_sigs_all.sort(key=lambda pair: -rank_key[pair[1]])
            x_sigs = x_sigs_all[:48]
            if not x_sigs:
                return False

            all_unused_sigs: list[tuple[tuple[int, ...], int]] = []
            for sig in sig_to_cands:
                y = _pick_unused(sig)
                if y is not None:
                    all_unused_sigs.append((sig, y))
            all_unused_sigs.sort(key=lambda pair: -rank_key[pair[1]])
            all_unused_sigs = all_unused_sigs[:96]

            rem_sigs = sorted(
                [(sig, idxs) for sig, idxs in rem_by_sig.items() if ci not in sig],
                key=lambda pair: rank_key[pair[1][0]],
            )[:64]

            # Bounded BFS over augmenting signature moves `(rem_plan, add_plan)`.
            # Handles direct adds, 1-for-1 swaps, 2-step swaps, multi-cap splits, and
            # up to 4-hop augmenting chains within a strict 500-state expansion budget.
            max_rem = 4
            max_add = 4
            max_expansions = 500
            expansions = 0
            queue: deque[tuple[tuple[tuple[int, ...], ...], tuple[tuple[int, ...], ...]]] = deque()
            visited: set[tuple[tuple[tuple[int, ...], ...], tuple[tuple[int, ...], ...]]] = set()

            for x_sig, _x in x_sigs:
                st = ((), (x_sig,))
                queue.append(st)
                visited.add(st)

            while queue and expansions < max_expansions:
                rem_plan, add_plan = queue.popleft()
                expansions += 1

                # Evaluate constraint deltas for this plan.
                delta: dict[int, int] = {}
                for sig in rem_plan:
                    for ck in sig:
                        delta[ck] = delta.get(ck, 0) - 1
                for sig in add_plan:
                    for ck in sig:
                        delta[ck] = delta.get(ck, 0) + 1

                cap_viol: int | None = None
                min_viol: int | None = None
                for ck, d in delta.items():
                    nc = int(counts[ck]) + d
                    mc = max_counts[ck]
                    if d > 0 and mc is not None and nc > mc:
                        cap_viol = ck
                        break
                    if d < 0 and nc < int(min_counts[ck]) and min_viol is None:
                        min_viol = ck

                slot_over = (len(selected) + len(add_plan) - len(rem_plan)) > target_total

                if cap_viol is None and min_viol is None and not slot_over:
                    mat = _materialize_move(list(rem_plan), list(add_plan), rem_by_sig)
                    if mat is not None:
                        _apply_swap(mat[0], mat[1])
                        return True
                    continue

                if cap_viol is not None:
                    if len(rem_plan) >= max_rem:
                        continue
                    for s_sig, s_list in rem_sigs:
                        if cap_viol not in s_sig:
                            continue
                        if rem_plan.count(s_sig) >= len(s_list):
                            continue
                        nxt_rem = tuple(sorted((*rem_plan, s_sig)))
                        nxt = (nxt_rem, add_plan)
                        if nxt not in visited:
                            visited.add(nxt)
                            queue.append(nxt)
                elif min_viol is not None:
                    if len(add_plan) >= max_add:
                        continue
                    for y_sig, _y in all_unused_sigs:
                        if min_viol not in y_sig:
                            continue
                        nxt_add = tuple(sorted((*add_plan, y_sig)))
                        nxt = (rem_plan, nxt_add)
                        if nxt not in visited:
                            visited.add(nxt)
                            queue.append(nxt)
                elif slot_over:
                    if len(rem_plan) >= max_rem:
                        continue
                    for s_sig, s_list in rem_sigs:
                        if rem_plan.count(s_sig) >= len(s_list):
                            continue
                        nxt_rem = tuple(sorted((*rem_plan, s_sig)))
                        nxt = (nxt_rem, add_plan)
                        if nxt not in visited:
                            visited.add(nxt)
                            queue.append(nxt)

            return False

        swapped_any = False
        max_steps = sum(max(0, int(min_counts[ci] - counts[ci])) for ci in range(num_c))
        for _step in range(max_steps):
            unmet = [ci for ci in range(num_c) if counts[ci] < min_counts[ci]]
            if not unmet:
                break
            progressed = False
            for ci in unmet:
                if _try_repair_one(ci):
                    swapped_any = True
                    progressed = True
                    break
            if not progressed:
                break

        if swapped_any:
            # Rebuild `available`, `sel_vec_count`, and `max_sim` cleanly after swaps.
            available.fill(True)
            available[zero_capped] = False
            for ci, mc in enumerate(max_counts):
                if mc is not None and counts[ci] >= mc and c_members[ci].size:
                    available[c_members[ci]] = False
            for g in selected_group_set:
                for m in group_to_members[g]:
                    available[m] = False
            if use_fps and vec_mat is not None and has_vec_arr is not None:
                max_sim.fill(-1.0)
                sel_vec_count = 0
                for s_idx in selected:
                    if has_vec_arr[s_idx]:
                        sel_vec_count += 1
                        sims = vec_mat @ vec_mat[s_idx]
                        np.maximum(max_sim, sims, out=max_sim)

    # Phase B1: Soft balance target fill for `balance_axes` as far as supply & hard caps allow.
    if num_b:
        exhausted_b: set[int] = set()
        while len(selected) < target_total:
            best_b: int | None = None
            best_b_key: tuple[int, float, int, int] | None = None
            best_b_pool: np.ndarray | None = None

            for bi in range(num_b):
                if bi in exhausted_b:
                    continue
                b_def = int(b_int_targets[bi] - b_counts[bi])
                if b_def <= 0:
                    continue
                arr = b_members[bi]
                pool = arr[available[arr]] if arr.size else arr
                if pool.size == 0:
                    exhausted_b.add(bi)
                    continue
                avail_g = int(np.unique(dup_groups[pool]).size) if has_multi_dup else int(pool.size)
                is_tight = 0 if avail_g <= b_def else 1
                frac_def = float(b_def) / float(max(1, int(b_int_targets[bi])))
                key = (is_tight, float(avail_g - b_def) if is_tight == 0 else -frac_def, avail_g, bi)
                if best_b_key is None or key < best_b_key:
                    best_b_key = key
                    best_b = bi
                    best_b_pool = pool

            if best_b is None or best_b_pool is None:
                break

            scores_arr, base_arr = _score_pool(best_b_pool, [], skip_balance_idx=best_b)
            winner_pos = int(np.argmax(scores_arr))
            _commit(int(best_b_pool[winner_pos]), float(base_arr[winner_pos]))

    # Phase B2: Fill remaining slots up to `target_total` using balance + quality + FPS diversity.
    while len(selected) < target_total:
        pool = np.flatnonzero(available)
        if pool.size == 0:
            break
        scores_arr, base_arr = _score_pool(pool, [])
        winner_pos = int(np.argmax(scores_arr))
        _commit(int(pool[winner_pos]), float(base_arr[winner_pos]))

    # Phase C: Ranked deduplicated runner-up bench (at most 1 per unused `dup_group_id`).
    # Keep images from unused groups (even if blocked by a positive `max_count` cap, so
    # backfill can draw from them if a member of that capped bucket is dropped), but exclude
    # any candidate belonging to a constraint with `max_count <= 0`.
    runner_up_indices: list[int] = []
    runner_up_scores: list[float] = []
    if runner_up_limit > 0:
        unused_cands: list[int] = [
            idx
            for idx in range(n)
            if not zero_capped[idx] and int(dup_groups[idx]) not in selected_group_set
        ]
        if unused_cands:
            u_arr = np.asarray(unused_cands, dtype=np.int32)
            # Score runner-ups by quality + diversity against the finalized selected set,
            # reusing `max_sim` (already maintained across all `n` candidates by `_commit`
            # and rebuilt after any Phase A2 repair swaps) and neutral `0.5` for `~hv_u`.
            if use_fps and sel_vec_count > 0 and has_vec_arr is not None:
                div_u = np.full(u_arr.size, 0.5, dtype=np.float32)
                hv_u = has_vec_arr[u_arr]
                if hv_u.any():
                    div_u[hv_u] = 1.0 - np.clip(max_sim[u_arr[hv_u]], 0.0, 1.0)
                u_scores = (w_qual * quality_scores[u_arr] + w_div * div_u).astype(np.float32)
            else:
                u_scores = quality_scores[u_arr].astype(np.float32, copy=True)

            order = np.argsort(-(u_scores + tie_noise[u_arr]))
            seen_ru_groups: set[int] = set()
            for pos in order.tolist():
                idx = int(u_arr[pos])
                g = int(dup_groups[idx])
                if g in seen_ru_groups:
                    continue
                seen_ru_groups.add(g)
                runner_up_indices.append(idx)
                runner_up_scores.append(float(u_scores[pos]))
                if len(runner_up_indices) >= runner_up_limit:
                    break

    reports = tuple(
        QuotaConstraintReport(
            axis=c.axis,
            value=c.value,
            min_count=c.min_count,
            max_count=c.max_count,
            supply_groups=c_supply_groups[ci],
            selected_count=int(counts[ci]),
            met=(int(counts[ci]) >= c.min_count),
            shortfall=max(0, c.min_count - int(counts[ci])),
        )
        for ci, c in enumerate(constraints)
    )

    return {
        "selected_indices": selected,
        "selected_scores": selected_scores,
        "runner_up_indices": runner_up_indices,
        "runner_up_scores": runner_up_scores,
        "constraint_reports": reports,
        "unique_group_count": unique_group_count,
        "elapsed_ms": (time.perf_counter() - t0) * 1000.0,
    }


async def _load_solver_pool(
    db: AsyncSession,
    dataset_id: str,
    *,
    scope_spec: dict[str, Any] | None,
    exclude_image_ids: set[str] | None,
    exclude_rejects: bool,
    rank_by: list[tuple[str, str]],
    dedupe_similarity: float | None,
    dedupe_across_videos: bool,
    needed_axes: dict[str, AttributeAxis],
    need_vectors: bool,
    include_image_ids: set[str] | None = None,
    exclude_dup_groups_of: set[str] | None = None,
) -> dict[str, Any]:
    """Load candidates, attribute memberships, quality scores, staleness, and CLIP dedupe groups."""
    empty_pool = {
        "image_ids": [],
        "quality_scores": np.empty(0, dtype=np.float32),
        "dup_groups": np.empty(0, dtype=np.int32),
        "attr_memberships": {},
        "vectors": None,
        "has_vec": None,
        "dedupe_groups_collapsed": 0,
        "missing_vector_count": 0,
        "missing_score_count": 0,
        "mixed_aesthetic_models": (),
        "stale_mask": np.empty(0, dtype=bool),
    }

    if scope_spec:
        cand_id_set = await make_set_service._eval_spec_ids(db, dataset_id, scope_spec)
    else:
        cand_id_set = set((await db.scalars(
            select(Image.id).where(Image.dataset_id == dataset_id)
        )).all())

    protected_ids = set(include_image_ids) if include_image_ids else set()
    if protected_ids:
        cand_id_set |= protected_ids

    dropped_for_dedupe = (set(exclude_dup_groups_of) - protected_ids) if exclude_dup_groups_of else set()
    excluded_all = ((set(exclude_image_ids) if exclude_image_ids else set()) | dropped_for_dedupe) - protected_ids
    if excluded_all:
        cand_id_set -= excluded_all

    if not cand_id_set:
        return empty_pool

    # Fetch image rows in chunks (deterministic order by id so tie-breaks are stable).
    rank_fields = [f for f, _ in rank_by]
    rank_cols = [getattr(Image, f) for f in rank_fields]
    load_clip = need_vectors or (dedupe_similarity is not None)

    rows_raw: list[dict[str, Any]] = []
    for chunk in chunked(sorted(cand_id_set)):
        cols = [
            Image.id,
            Image.filename,
            Image.subfolder,
            Image.source_video_id,
            Image.source_timestamp_ms,
            Image.width,
            Image.height,
            Image.created_at,
            Image.blur_score,
            Image.aesthetic_score,
            Image.aesthetic_model,
            Image.phash,
            Image.pixel_tag,
        ]
        if load_clip:
            cols.append(Image.clip_embedding)
        for f, col in zip(rank_fields, rank_cols, strict=True):
            if f not in ("blur_score", "aesthetic_score"):
                cols.append(col)

        res = (await db.execute(
            select(*cols).where(Image.dataset_id == dataset_id, Image.id.in_(chunk))
        )).mappings().all()
        for r in res:
            in_rej = is_under_rejects(r["subfolder"])
            if (
                exclude_rejects
                and in_rej
                and not (scope_spec and scope_spec.get("in_rejects") is True)
                and r["id"] not in protected_ids
            ):
                continue
            rows_raw.append(dict(r))

    rows_raw.sort(key=lambda r: r["id"])
    image_ids = [r["id"] for r in rows_raw]
    n = len(image_ids)
    if n == 0:
        return empty_pool

    id_to_idx = {iid: i for i, iid in enumerate(image_ids)}

    # CLIP vectors & optional near-duplicate grouping (pure-NumPy CPU on default executor).
    # Run before quality/attribute aggregation so dropped images' near-duplicate twins are
    # excluded from the surviving candidate pool cleanly (except surviving keeps).
    vectors: np.ndarray | None = None
    has_vec: np.ndarray | None = None
    dup_groups = np.arange(n, dtype=np.int32)
    dedupe_groups_collapsed = 0
    missing_vector_count = 0

    if load_clip:
        nd_cands: list[near_duplicate_service._Candidate] = []
        nd_blobs: list[bytes] = []
        vec_positions: list[int] = []
        vec_blobs: list[bytes] = []
        pre_missing = 0

        for idx, r in enumerate(rows_raw):
            blob = r.get("clip_embedding")
            if near_duplicate_service._is_finite_blob(blob):
                vec_positions.append(idx)
                vec_blobs.append(blob)
                if dedupe_similarity is not None:
                    nd_cands.append(near_duplicate_service._Candidate(
                        image_id=r["id"],
                        filename=r["filename"] or "",
                        phash=r.get("phash"),
                        source_video_id=r.get("source_video_id"),
                        source_timestamp_ms=r.get("source_timestamp_ms"),
                        blur_score=r.get("blur_score"),
                        aesthetic_score=r.get("aesthetic_score"),
                        aesthetic_model=r.get("aesthetic_model"),
                        width=r.get("width"),
                        height=r.get("height"),
                        created_at=r.get("created_at"),
                        in_rejects=is_under_rejects(r.get("subfolder")),
                    ))
                    nd_blobs.append(blob)
            else:
                pre_missing += 1

        # Include dropped images during backfill dedupe grouping so any near-duplicate twin
        # in the same dup_group_id as a dropped image is also excluded (unless protected).
        if dedupe_similarity is not None and dropped_for_dedupe:
            for chunk in chunked(sorted(dropped_for_dedupe)):
                drows = (await db.execute(
                    select(
                        Image.id,
                        Image.filename,
                        Image.subfolder,
                        Image.source_video_id,
                        Image.source_timestamp_ms,
                        Image.width,
                        Image.height,
                        Image.created_at,
                        Image.blur_score,
                        Image.aesthetic_score,
                        Image.aesthetic_model,
                        Image.phash,
                        Image.clip_embedding,
                    ).where(Image.dataset_id == dataset_id, Image.id.in_(chunk))
                )).mappings().all()
                for r in drows:
                    blob = r.get("clip_embedding")
                    if near_duplicate_service._is_finite_blob(blob):
                        nd_cands.append(near_duplicate_service._Candidate(
                            image_id=r["id"],
                            filename=r["filename"] or "",
                            phash=r.get("phash"),
                            source_video_id=r.get("source_video_id"),
                            source_timestamp_ms=r.get("source_timestamp_ms"),
                            blur_score=r.get("blur_score"),
                            aesthetic_score=r.get("aesthetic_score"),
                            aesthetic_model=r.get("aesthetic_model"),
                            width=r.get("width"),
                            height=r.get("height"),
                            created_at=r.get("created_at"),
                            in_rejects=is_under_rejects(r.get("subfolder")),
                        ))
                        nd_blobs.append(blob)

        def _prep_vectors_and_dedupe():
            v_arr = None
            hv_arr = np.zeros(n, dtype=bool)
            extra_missing = 0
            if vec_blobs:
                decoded, valid = near_duplicate_service._decode_and_normalise(list(vec_blobs))
                extra_missing = int((~valid).sum())
                if valid.any():
                    dim = decoded.shape[1]
                    v_arr = np.zeros((n, dim), dtype=np.float32)
                    for pos_i, is_ok in enumerate(valid.tolist()):
                        if is_ok:
                            orig_idx = vec_positions[pos_i]
                            v_arr[orig_idx] = decoded[pos_i]
                            hv_arr[orig_idx] = True

            groups_arr = np.arange(n, dtype=np.int32)
            excluded_twins: set[int] = set()
            nd_error = None
            if dedupe_similarity is not None and nd_blobs:
                nd_res = near_duplicate_service.compute_near_duplicates_sync(
                    nd_cands,
                    nd_blobs,
                    total_candidates=len(nd_cands),
                    skipped_flagged=0,
                    pre_missing_vector=pre_missing,
                    similarity_min=dedupe_similarity,
                    across_videos=dedupe_across_videos,
                    keep_by="blur_score",
                    include_flagged=True,
                )
                if nd_res.error:
                    nd_error = nd_res.error
                else:
                    next_gid = 0
                    assigned: set[int] = set()
                    for grp in nd_res.groups:
                        has_dropped = bool(dropped_for_dedupe) and any(
                            mem.image_id in dropped_for_dedupe for mem in grp.members
                        )
                        gid = next_gid
                        next_gid += 1
                        for mem in grp.members:
                            mi = id_to_idx.get(mem.image_id)
                            if mi is None:
                                continue
                            if has_dropped and mem.image_id not in protected_ids:
                                excluded_twins.add(mi)
                            else:
                                groups_arr[mi] = gid
                                assigned.add(mi)
                    for i in range(n):
                        if i not in assigned and i not in excluded_twins:
                            groups_arr[i] = next_gid
                            next_gid += 1
            return v_arr, hv_arr, pre_missing + extra_missing, groups_arr, excluded_twins, nd_error

        loop = asyncio.get_running_loop()
        vectors, has_vec, missing_vector_count, dup_groups, excluded_twins, nd_err = (
            await loop.run_in_executor(None, _prep_vectors_and_dedupe)
        )
        if nd_err:
            if "pairwise limit" in nd_err:
                prefix = nd_err.split(". ", 1)[0]
                if dedupe_across_videos:
                    nd_err = (
                        f"{prefix}. Turn off near-duplicate grouping "
                        "(clear Near-dupe threshold, set dedupe_similarity=null, or pass no_dedupe=true), "
                        "keep dedupe_across_videos=false for video frames, or narrow the scope."
                    )
                else:
                    nd_err = (
                        f"{prefix}. Turn off near-duplicate grouping "
                        "(clear Near-dupe threshold, set dedupe_similarity=null, or pass no_dedupe=true), "
                        "or narrow the scope (keep dedupe_across_videos=false for video frames)."
                    )
            raise ValueError(nd_err)

        if excluded_twins:
            keep_mask = np.ones(n, dtype=bool)
            keep_mask[list(excluded_twins)] = False
            rows_raw = [r for i, r in enumerate(rows_raw) if keep_mask[i]]
            image_ids = [r["id"] for r in rows_raw]
            n = len(image_ids)
            if n == 0:
                return empty_pool
            id_to_idx = {iid: i for i, iid in enumerate(image_ids)}
            dup_groups = dup_groups[keep_mask]
            if vectors is not None:
                vectors = vectors[keep_mask]
            if has_vec is not None:
                has_vec = has_vec[keep_mask]
                missing_vector_count = int((~has_vec).sum())

        dedupe_groups_collapsed = max(0, n - len(set(dup_groups.tolist())))

    # Quality scores & mixed aesthetic model warning.
    score_cols: dict[str, list[float | None]] = {
        f: [r.get(f) for r in rows_raw] for f in rank_fields
    }
    quality_scores, missing_score_count = _compute_quality_scores(image_ids, score_cols, rank_by)
    mixed_models: tuple[str, ...] = ()
    if "aesthetic_score" in rank_fields:
        models_seen = sorted({
            str(r["aesthetic_model"])
            for r in rows_raw
            if r.get("aesthetic_score") is not None and r.get("aesthetic_model")
        })
        if len(models_seen) > 1:
            mixed_models = tuple(models_seen)

    # Attribute memberships and staleness flags across solved axes.
    attr_memberships: dict[tuple[str, str], list[int]] = {}
    stale_mask = np.zeros(n, dtype=bool)
    axis_id_to_axis = {ax.id: ax for ax in needed_axes.values()}
    if axis_id_to_axis:
        axis_ids = list(axis_id_to_axis.keys())
        for chunk in chunked(image_ids):
            arows = (await db.execute(
                select(
                    ImageAttribute.image_id,
                    ImageAttribute.axis_id,
                    ImageAttribute.value_key,
                    ImageAttribute.source,
                    ImageAttribute.pixel_tag,
                    ImageAttribute.rubric_hash,
                )
                .where(
                    ImageAttribute.image_id.in_(chunk),
                    ImageAttribute.axis_id.in_(axis_ids),
                )
            )).all()
            for iid, aid, vkey, src, row_ptag, row_rhash in arows:
                idx = id_to_idx.get(iid)
                ax = axis_id_to_axis.get(aid)
                if idx is not None and ax is not None:
                    attr_memberships.setdefault((ax.key, vkey), []).append(idx)
                    if attribute_service.is_row_stale(
                        row_ptag,
                        rows_raw[idx].get("pixel_tag"),
                        src,
                        row_rhash,
                        ax.rubric_hash,
                    ):
                        stale_mask[idx] = True

    return {
        "image_ids": image_ids,
        "quality_scores": quality_scores,
        "dup_groups": dup_groups,
        "attr_memberships": attr_memberships,
        "vectors": vectors,
        "has_vec": has_vec,
        "dedupe_groups_collapsed": dedupe_groups_collapsed,
        "missing_vector_count": missing_vector_count,
        "missing_score_count": missing_score_count,
        "mixed_aesthetic_models": mixed_models,
        "stale_mask": stale_mask,
    }


def _build_balance_buckets(
    norm_balance: list[str],
    axes_by_key: dict[str, AttributeAxis],
    attr_memberships: dict[tuple[str, str], list[int]],
    norm_constraints: list[QuotaConstraint],
    target_total: int,
) -> list[tuple[str, str, list[int], float]]:
    """Build soft even-share balance buckets, excluding values hard-capped at 0."""
    zero_capped_pairs = {
        (c.axis, c.value)
        for c in norm_constraints
        if c.max_count is not None and c.max_count <= 0
    }
    balance_buckets: list[tuple[str, str, list[int], float]] = []
    for ax_key in norm_balance:
        ax = axes_by_key[ax_key]
        present_vals = [
            str(v.get("key") or "")
            for v in (ax.allowed_values or [])
            if isinstance(v, dict)
            and (ax_key, str(v.get("key") or "")) not in zero_capped_pairs
            and attr_memberships.get((ax_key, str(v.get("key") or "")))
        ]
        if not present_vals:
            continue
        even_share = float(target_total) / float(len(present_vals))
        for vkey in present_vals:
            balance_buckets.append((ax_key, vkey, attr_memberships[(ax_key, vkey)], even_share))
    return balance_buckets


def _build_balance_summary(
    selected_indices: list[int],
    needed_axes: dict[str, AttributeAxis],
    attr_memberships: dict[tuple[str, str], list[int]],
) -> dict[str, dict[str, int]]:
    sel_set = set(selected_indices)
    out: dict[str, dict[str, int]] = {}
    for ax_key, ax in needed_axes.items():
        val_counts: dict[str, int] = {}
        for v in (ax.allowed_values or []):
            if not isinstance(v, dict):
                continue
            vkey = str(v.get("key") or "")
            if not vkey:
                continue
            mems = attr_memberships.get((ax_key, vkey), ())
            val_counts[vkey] = sum(1 for i in mems if i in sel_set)
        out[ax_key] = val_counts
    return out


async def solve_and_save_quota_set(
    db: AsyncSession,
    *,
    dataset_id: str,
    target_total: int,
    constraints: list[dict[str, Any]],
    balance_axes: list[str] | None = None,
    scope_spec: dict[str, Any] | None = None,
    exclude_rejects: bool = True,
    dedupe_similarity: float | None = DEFAULT_DEDUPE_SIMILARITY,
    dedupe_across_videos: bool = False,
    rank_by: list[tuple[str, str]] | None = None,
    diversity_weight: float = DEFAULT_DIVERSITY_WEIGHT,
    runner_up_limit: int | None = None,
    chat_id: str | None = None,
    save_set: bool = True,
    seed: str = "",
) -> QuotaSolveResult:
    """Solve multi-axis quotas over `dataset_id` and optionally save a `ChatImageSet(kind='quota_set')`.

    Flushes without committing when `save_set=True` so callers (either an HTTP router or the
    analyst tool loop) control the transaction boundary.
    """
    if target_total < 1 or target_total > MAX_TARGET_TOTAL:
        raise ValueError(f"target_total must be between 1 and {MAX_TARGET_TOTAL}")
    if dedupe_similarity is not None:
        if (
            not math.isfinite(dedupe_similarity)
            or dedupe_similarity < near_duplicate_service.SIMILARITY_MIN_FLOOR
            or dedupe_similarity > near_duplicate_service.SIMILARITY_MIN_CEIL
        ):
            raise ValueError(
                f"dedupe_similarity must be between {near_duplicate_service.SIMILARITY_MIN_FLOOR} "
                f"and {near_duplicate_service.SIMILARITY_MIN_CEIL}"
            )
    if not math.isfinite(diversity_weight) or diversity_weight < 0.0 or diversity_weight > 1.0:
        raise ValueError("diversity_weight must be between 0.0 and 1.0")

    validated_scope: dict[str, Any] | None = None
    if scope_spec is not None:
        if not isinstance(scope_spec, dict):
            raise ValueError("scope_spec must be an object")
        try:
            validated_scope = FilterSpec.model_validate(scope_spec).model_dump(exclude_none=True) or None
        except ValidationError as exc:
            err0 = exc.errors()[0] if exc.errors() else {}
            loc = ".".join(str(p) for p in err0.get("loc") or ())
            msg = err0.get("msg") or str(exc)
            detail = f"{loc}: {msg}" if loc else msg
            raise ValueError(f"Invalid scope_spec: {detail}") from exc

    axes = list((await db.execute(
        select(AttributeAxis)
        .where(AttributeAxis.dataset_id == dataset_id)
        .order_by(AttributeAxis.sort_order, AttributeAxis.created_at, AttributeAxis.id)
    )).scalars().all())
    axes_by_key = {a.key: a for a in axes}

    norm_constraints = _normalize_constraints(constraints, axes_by_key, target_total)
    norm_balance: list[str] = []
    for raw_ax in (balance_axes or []):
        akey = str(raw_ax or "").strip().lower()
        if not akey:
            continue
        if akey not in axes_by_key:
            raise ValueError(f"Unknown balance axis {akey!r}")
        if akey not in norm_balance:
            norm_balance.append(akey)
    norm_rank = _normalize_rank_by(rank_by)

    needed_keys = {c.axis for c in norm_constraints} | set(norm_balance)
    needed_axes = {k: axes_by_key[k] for k in needed_keys}

    pool = await _load_solver_pool(
        db,
        dataset_id,
        scope_spec=validated_scope,
        exclude_image_ids=None,
        exclude_rejects=exclude_rejects,
        rank_by=norm_rank,
        dedupe_similarity=dedupe_similarity,
        dedupe_across_videos=dedupe_across_videos,
        needed_axes=needed_axes,
        need_vectors=(diversity_weight > 0.0),
    )

    image_ids: list[str] = pool["image_ids"]
    attr_memberships: dict[tuple[str, str], list[int]] = pool["attr_memberships"]
    balance_buckets = _build_balance_buckets(
        norm_balance, axes_by_key, attr_memberships, norm_constraints, target_total
    )

    ru_cap = (
        runner_up_limit
        if runner_up_limit is not None
        else min(max(target_total, 200), _DEFAULT_RUNNER_UP_CAP)
    )
    eff_seed = seed or f"quota:{dataset_id}:{target_total}"

    loop = asyncio.get_running_loop()
    solved = await loop.run_in_executor(
        None,
        lambda: solve_quota_sync(
            image_ids=image_ids,
            quality_scores=pool["quality_scores"],
            dup_groups=pool["dup_groups"],
            attr_memberships=attr_memberships,
            constraints=norm_constraints,
            balance_buckets=balance_buckets,
            target_total=target_total,
            vectors=pool["vectors"],
            has_vec=pool["has_vec"],
            diversity_weight=diversity_weight,
            runner_up_limit=ru_cap,
            seed=eff_seed,
        ),
    )

    sel_idx: list[int] = solved["selected_indices"]
    sel_scores: list[float] = solved["selected_scores"]
    ru_idx: list[int] = solved["runner_up_indices"]
    ru_scores: list[float] = solved["runner_up_scores"]
    dup_groups: np.ndarray = pool["dup_groups"]
    stale_mask: np.ndarray = pool["stale_mask"]
    stale_candidate_count = int(stale_mask.sum()) if stale_mask.size else 0
    stale_selected_count = sum(1 for i in sel_idx if bool(stale_mask[i]))

    sel_ids = tuple(image_ids[i] for i in sel_idx)
    sel_gids = tuple(int(dup_groups[i]) for i in sel_idx)
    ru_ids = tuple(image_ids[i] for i in ru_idx)
    ru_gids = tuple(int(dup_groups[i]) for i in ru_idx)
    bal_summary = _build_balance_summary(sel_idx, needed_axes, attr_memberships)

    set_id: str | None = None
    if save_set and sel_ids:
        priv_cats = await image_set_service.spec_query_privacy_categories(db, dataset_id, validated_scope)
        if needed_keys:
            priv_cats.add("identity")
        members: list[tuple[str, int | None, str | None, float | None, int]] = []
        for rank_i, (iid, gid, sc) in enumerate(zip(sel_ids, sel_gids, sel_scores, strict=True)):
            members.append((iid, gid, "keep", float(sc), rank_i))
        base_rank = len(members)
        for offset, (iid, gid, sc) in enumerate(zip(ru_ids, ru_gids, ru_scores, strict=True)):
            members.append((iid, gid, "runner_up", float(sc), base_rank + offset))

        recipe = {
            "target_total": target_total,
            "constraints": [
                {
                    "axis": c.axis,
                    "value": c.value,
                    "min_count": c.min_count,
                    **({"max_count": c.max_count} if c.max_count is not None else {}),
                }
                for c in norm_constraints
            ],
            "balance_axes": norm_balance,
            "exclude_rejects": exclude_rejects,
            "dedupe_similarity": dedupe_similarity,
            "dedupe_across_videos": dedupe_across_videos,
            "rank_by": [{"field": f, "direction": d} for f, d in norm_rank],
            "diversity_weight": diversity_weight,
            **({"scope_spec": dict(validated_scope)} if validated_scope else {}),
            "selected_count": len(sel_ids),
            "runner_up_count": len(ru_ids),
            "shortfall_count": sum(r.shortfall for r in solved["constraint_reports"]),
        }
        img_set = await image_set_service.create_set(
            db,
            chat_id=chat_id,
            dataset_id=dataset_id,
            kind="quota_set",
            recipe=recipe,
            privacy_categories=priv_cats,
            members=members,
        )
        set_id = img_set.id

    return QuotaSolveResult(
        selected_ids=sel_ids,
        selected_scores=tuple(sel_scores),
        selected_groups=sel_gids,
        runner_up_ids=ru_ids,
        runner_up_scores=tuple(ru_scores),
        runner_up_groups=ru_gids,
        target_total=target_total,
        candidate_count=len(image_ids),
        unique_group_count=int(solved["unique_group_count"]),
        dedupe_groups_collapsed=int(pool["dedupe_groups_collapsed"]),
        missing_vector_count=int(pool["missing_vector_count"]),
        missing_score_count=int(pool["missing_score_count"]),
        mixed_aesthetic_models=pool["mixed_aesthetic_models"],
        constraint_reports=solved["constraint_reports"],
        balance_summary=bal_summary,
        elapsed_ms=float(solved["elapsed_ms"]),
        set_id=set_id,
        stale_candidate_count=stale_candidate_count,
        stale_selected_count=stale_selected_count,
    )


async def backfill_quota_set(
    db: AsyncSession,
    *,
    dataset_id: str,
    parent_set_id: str,
    drop_image_ids: list[str],
    chat_id: str | None = None,
    seed: str = "",
) -> QuotaSolveResult:
    """Create a new immutable child `ChatImageSet(kind='quota_set')` after dropping images.

    Preserves every surviving `part="keep"` member of `parent_set_id`, excludes all dropped
    images (including any accumulated `dropped_image_ids` from prior backfills) along with
    their near-duplicate groups, and fills open slots from the remaining pool / runner-ups
    while enforcing the parent set's constraints, near-duplicate groups, and FPS diversity.
    Never mutates `parent_set_id`.
    """
    parent = await image_set_service.get_set(db, dataset_id, parent_set_id)
    if parent is None:
        raise KeyError("Parent image set not found in this dataset")
    if parent.kind != "quota_set":
        raise ValueError("Only quota_set image sets support quota backfill")

    recipe = parent.recipe if isinstance(parent.recipe, dict) else {}
    target_total = int(recipe.get("target_total") or 0)
    raw_constraints = recipe.get("constraints") if isinstance(recipe.get("constraints"), list) else []
    balance_axes = recipe.get("balance_axes") if isinstance(recipe.get("balance_axes"), list) else []
    scope_spec = recipe.get("scope_spec") if isinstance(recipe.get("scope_spec"), dict) else None
    exclude_rejects = bool(recipe.get("exclude_rejects", True))
    dedupe_similarity = recipe.get("dedupe_similarity")
    dedupe_across_videos = bool(recipe.get("dedupe_across_videos", False))
    diversity_weight = float(recipe.get("diversity_weight", DEFAULT_DIVERSITY_WEIGHT))
    raw_rank = recipe.get("rank_by") if isinstance(recipe.get("rank_by"), list) else None
    rank_by = (
        [(str(r["field"]), str(r.get("direction") or "desc")) for r in raw_rank if isinstance(r, dict) and r.get("field")]
        if raw_rank is not None
        else list(DEFAULT_RANK_BY)
    )

    prior_dropped = {
        str(x) for x in (recipe.get("dropped_image_ids") or []) if isinstance(x, str) and x
    }
    new_dropped = {str(x) for x in drop_image_ids if isinstance(x, str) and x}
    all_dropped = prior_dropped | new_dropped

    # Load surviving `part="keep"` members in rank order.
    parent_keeps = list((await db.scalars(
        select(ChatImageSetMember.image_id)
        .where(
            ChatImageSetMember.set_id == parent.id,
            ChatImageSetMember.part == "keep",
        )
        .order_by(ChatImageSetMember.rank)
    )).all())
    surviving_keep_ids = [iid for iid in parent_keeps if iid not in all_dropped]
    if target_total <= 0:
        target_total = max(1, len(parent_keeps))

    axes = list((await db.execute(
        select(AttributeAxis)
        .where(AttributeAxis.dataset_id == dataset_id)
        .order_by(AttributeAxis.sort_order, AttributeAxis.created_at, AttributeAxis.id)
    )).scalars().all())
    axes_by_key = {a.key: a for a in axes}

    # Drop constraints referencing axes/values that were deleted since the parent set was created.
    live_constraints_raw = [
        c for c in raw_constraints
        if isinstance(c, dict)
        and str(c.get("axis") or "") in axes_by_key
        and str(c.get("value") or "") in {
            str(v.get("key") or "")
            for v in (axes_by_key[str(c.get("axis") or "")].allowed_values or [])
            if isinstance(v, dict)
        }
    ]
    norm_constraints = _normalize_constraints(live_constraints_raw, axes_by_key, target_total)
    norm_balance = [str(a) for a in balance_axes if str(a) in axes_by_key]
    norm_rank = _normalize_rank_by(rank_by)
    needed_keys = {c.axis for c in norm_constraints} | set(norm_balance)
    needed_axes = {k: axes_by_key[k] for k in needed_keys}

    pool = await _load_solver_pool(
        db,
        dataset_id,
        scope_spec=scope_spec,
        exclude_image_ids=None,
        exclude_rejects=exclude_rejects,
        rank_by=norm_rank,
        dedupe_similarity=float(dedupe_similarity) if isinstance(dedupe_similarity, (int, float)) else None,
        dedupe_across_videos=dedupe_across_videos,
        needed_axes=needed_axes,
        need_vectors=(diversity_weight > 0.0),
        include_image_ids=set(surviving_keep_ids),
        exclude_dup_groups_of=all_dropped,
    )

    image_ids: list[str] = pool["image_ids"]
    id_to_idx = {iid: i for i, iid in enumerate(image_ids)}
    preselected = [id_to_idx[iid] for iid in surviving_keep_ids if iid in id_to_idx]
    attr_memberships: dict[tuple[str, str], list[int]] = pool["attr_memberships"]
    balance_buckets = _build_balance_buckets(
        norm_balance, axes_by_key, attr_memberships, norm_constraints, target_total
    )

    ru_cap = min(max(target_total, 200), _DEFAULT_RUNNER_UP_CAP)
    eff_seed = seed or f"quota_backfill:{parent.id}:{len(all_dropped)}"

    loop = asyncio.get_running_loop()
    solved = await loop.run_in_executor(
        None,
        lambda: solve_quota_sync(
            image_ids=image_ids,
            quality_scores=pool["quality_scores"],
            dup_groups=pool["dup_groups"],
            attr_memberships=attr_memberships,
            constraints=norm_constraints,
            balance_buckets=balance_buckets,
            target_total=target_total,
            vectors=pool["vectors"],
            has_vec=pool["has_vec"],
            diversity_weight=diversity_weight,
            runner_up_limit=ru_cap,
            preselected_indices=preselected,
            seed=eff_seed,
        ),
    )

    sel_idx: list[int] = solved["selected_indices"]
    sel_scores: list[float] = solved["selected_scores"]
    ru_idx: list[int] = solved["runner_up_indices"]
    ru_scores: list[float] = solved["runner_up_scores"]
    dup_groups: np.ndarray = pool["dup_groups"]
    stale_mask: np.ndarray = pool["stale_mask"]
    stale_candidate_count = int(stale_mask.sum()) if stale_mask.size else 0
    stale_selected_count = sum(1 for i in sel_idx if bool(stale_mask[i]))

    sel_ids = tuple(image_ids[i] for i in sel_idx)
    sel_gids = tuple(int(dup_groups[i]) for i in sel_idx)
    ru_ids = tuple(image_ids[i] for i in ru_idx)
    ru_gids = tuple(int(dup_groups[i]) for i in ru_idx)
    bal_summary = _build_balance_summary(sel_idx, needed_axes, attr_memberships)

    priv_cats = set(str(c) for c in (parent.privacy_categories or []) if c)
    priv_cats |= await image_set_service.spec_query_privacy_categories(db, dataset_id, scope_spec)
    if needed_keys:
        priv_cats.add("identity")

    set_id: str | None = None
    if sel_ids:
        members: list[tuple[str, int | None, str | None, float | None, int]] = []
        for rank_i, (iid, gid, sc) in enumerate(zip(sel_ids, sel_gids, sel_scores, strict=True)):
            members.append((iid, gid, "keep", float(sc), rank_i))
        base_rank = len(members)
        for offset, (iid, gid, sc) in enumerate(zip(ru_ids, ru_gids, ru_scores, strict=True)):
            members.append((iid, gid, "runner_up", float(sc), base_rank + offset))

        child_recipe = {
            **recipe,
            "parent_set_id": parent.id,
            "dropped_image_ids": sorted(all_dropped),
            "selected_count": len(sel_ids),
            "runner_up_count": len(ru_ids),
            "shortfall_count": sum(r.shortfall for r in solved["constraint_reports"]),
        }
        img_set = await image_set_service.create_set(
            db,
            chat_id=chat_id if chat_id is not None else parent.chat_id,
            dataset_id=dataset_id,
            kind="quota_set",
            recipe=child_recipe,
            privacy_categories=priv_cats,
            members=members,
        )
        set_id = img_set.id

    return QuotaSolveResult(
        selected_ids=sel_ids,
        selected_scores=tuple(sel_scores),
        selected_groups=sel_gids,
        runner_up_ids=ru_ids,
        runner_up_scores=tuple(ru_scores),
        runner_up_groups=ru_gids,
        target_total=target_total,
        candidate_count=len(image_ids),
        unique_group_count=int(solved["unique_group_count"]),
        dedupe_groups_collapsed=int(pool["dedupe_groups_collapsed"]),
        missing_vector_count=int(pool["missing_vector_count"]),
        missing_score_count=int(pool["missing_score_count"]),
        mixed_aesthetic_models=pool["mixed_aesthetic_models"],
        constraint_reports=solved["constraint_reports"],
        balance_summary=bal_summary,
        elapsed_ms=float(solved["elapsed_ms"]),
        set_id=set_id,
        parent_set_id=parent.id,
        dropped_count=len(all_dropped),
        stale_candidate_count=stale_candidate_count,
        stale_selected_count=stale_selected_count,
    )
