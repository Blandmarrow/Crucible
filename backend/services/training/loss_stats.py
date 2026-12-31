"""Loss-series downsampling, summary, and checkpoint windowed statistics."""

from __future__ import annotations

import bisect
from collections.abc import Sequence
from typing import Any

from backend.services.training.types import (
    CHECKPOINT_LOSS_WINDOW,
    LOSS_CURVE_MAX_POINTS,
    LossPoint,
    LossSeries,
)

_RESERVED_CURVE_KEYS = frozenset({"step", "loss", "lr", "epoch"})

__all__ = [
    "_RESERVED_CURVE_KEYS",
    "_bucket_average",
    "_bucket_slice",
    "_normalize_curve_extra_key",
    "_point_to_curve_dict",
    "checkpoint_loss_stats",
    "downsample_loss_curve",
    "resolve_epoch_at_step",
    "summarize_loss_series",
]


def _normalize_curve_extra_key(key: str) -> str:
    """Convert metric keys like `loss/normal` into flat curve keys like `loss_normal`."""
    return key.replace("/", "_")


def _point_to_curve_dict(point: LossPoint) -> dict[str, Any]:
    """Serialize one `LossPoint` into the JSON dict shape used by `loss_curve_json`."""
    out: dict[str, Any] = {"step": point.step, "loss": point.loss}
    if point.lr is not None:
        out["lr"] = point.lr
    if point.epoch is not None:
        out["epoch"] = point.epoch
    if point.extras:
        for key, val in sorted(point.extras.items()):
            flat_key = _normalize_curve_extra_key(key)
            if flat_key not in _RESERVED_CURVE_KEYS:
                out[flat_key] = val
    return out


def _bucket_average(bucket: Sequence[LossPoint]) -> dict[str, Any]:
    """Aggregate one contiguous slice of `LossPoint`s into a single curve point."""
    n = len(bucket)
    mid_step = bucket[n // 2].step
    out: dict[str, Any] = {
        "step": mid_step,
        "loss": sum(p.loss for p in bucket) / n,
    }
    lrs = [p.lr for p in bucket if p.lr is not None]
    if lrs:
        out["lr"] = sum(lrs) / len(lrs)
    epochs = [p.epoch for p in bucket if p.epoch is not None]
    if epochs:
        out["epoch"] = sum(epochs) / len(epochs)

    extra_acc: dict[str, list[float]] = {}
    for p in bucket:
        if p.extras:
            for key, val in p.extras.items():
                flat_key = _normalize_curve_extra_key(key)
                if flat_key not in _RESERVED_CURVE_KEYS:
                    extra_acc.setdefault(flat_key, []).append(val)
    for flat_key, vals in sorted(extra_acc.items()):
        out[flat_key] = sum(vals) / len(vals)
    return out


def _bucket_slice(segment: Sequence[LossPoint], count: int) -> list[dict[str, Any]]:
    """Split `segment` into up to `count` evenly sized contiguous buckets."""
    n = len(segment)
    if n == 0 or count <= 0:
        return []
    if n <= count:
        return [_point_to_curve_dict(p) for p in segment]

    result: list[dict[str, Any]] = []
    for i in range(count):
        start = (i * n) // count
        end = ((i + 1) * n) // count
        if end > start:
            result.append(_bucket_average(segment[start:end]))
    return result


def downsample_loss_curve(
    points: Sequence[LossPoint],
    max_points: int = LOSS_CURVE_MAX_POINTS,
) -> list[dict[str, Any]]:
    """Downsample a loss series to at most `max_points` bucket-averaged dicts.

    Always preserves the exact first step, exact last step, and exact global
    minimum loss step while keeping output steps monotonically ordered.
    """
    if not points or max_points <= 0:
        return []

    ordered = sorted(points, key=lambda p: p.step)
    n = len(ordered)
    if n <= max_points:
        return [_point_to_curve_dict(p) for p in ordered]
    if max_points == 1:
        return [_point_to_curve_dict(ordered[0])]
    if max_points == 2:
        return [_point_to_curve_dict(ordered[0]), _point_to_curve_dict(ordered[-1])]

    min_idx = min(range(n), key=lambda i: ordered[i].loss)
    if min_idx == 0 or min_idx == n - 1:
        interior = ordered[1:-1]
        return [
            _point_to_curve_dict(ordered[0]),
            *_bucket_slice(interior, max_points - 2),
            _point_to_curve_dict(ordered[-1]),
        ]

    left = ordered[1:min_idx]
    right = ordered[min_idx + 1 : -1]
    budget = max_points - 3
    total_interior = len(left) + len(right)
    if total_interior == 0 or budget <= 0:
        left_budget, right_budget = 0, 0
    elif not left:
        left_budget, right_budget = 0, budget
    elif not right:
        left_budget, right_budget = budget, 0
    else:
        left_budget = round(budget * len(left) / total_interior)
        if budget >= 2:
            left_budget = max(1, min(budget - 1, left_budget))
        right_budget = budget - left_budget

    return [
        _point_to_curve_dict(ordered[0]),
        *_bucket_slice(left, left_budget),
        _point_to_curve_dict(ordered[min_idx]),
        *_bucket_slice(right, right_budget),
        _point_to_curve_dict(ordered[-1]),
    ]


def summarize_loss_series(series: LossSeries) -> dict[str, Any]:
    """Compute compact summary stats for `TrainingRun.loss_summary_json`."""
    if not series.points:
        return {
            "source": series.source,
            "total_steps": 0,
            "min_loss": None,
            "min_loss_step": None,
            "final_loss": None,
            "metric_keys": list(series.metric_keys),
        }

    ordered = sorted(series.points, key=lambda p: p.step)
    min_pt = min(ordered, key=lambda p: p.loss)
    return {
        "source": series.source,
        "total_steps": len(ordered),
        "min_loss": min_pt.loss,
        "min_loss_step": min_pt.step,
        "final_loss": ordered[-1].loss,
        "metric_keys": list(series.metric_keys),
    }


def checkpoint_loss_stats(
    series: LossSeries | None,
    step: int,
    window: int = CHECKPOINT_LOSS_WINDOW,
) -> tuple[float | None, float | None, dict[str, float] | None]:
    """Compute windowed mean loss, latest LR, and extra loss averages at `step`.

    Averages the last `window` logged steps `<= step`. Returns `(None, None, None)`
    when no logged step exists at or before `step` (for example, step 0 baseline).
    """
    if series is None or not series.points or window <= 0:
        return (None, None, None)

    ordered = sorted(series.points, key=lambda p: p.step)
    steps = [p.step for p in ordered]
    cutoff = bisect.bisect_right(steps, step)
    if cutoff == 0:
        return (None, None, None)

    eligible = ordered[:cutoff]
    tail = eligible[-window:]
    loss_mean = sum(p.loss for p in tail) / len(tail)

    lr_val: float | None = None
    for p in reversed(eligible):
        if p.lr is not None:
            lr_val = p.lr
            break

    extra_acc: dict[str, list[float]] = {}
    for p in tail:
        if p.extras:
            for key, val in p.extras.items():
                extra_acc.setdefault(key, []).append(val)
    metrics_json = (
        {key: sum(vals) / len(vals) for key, vals in sorted(extra_acc.items())}
        if extra_acc
        else None
    )
    return (loss_mean, lr_val, metrics_json)


def resolve_epoch_at_step(series: LossSeries | None, step: int) -> float | None:
    """Return the epoch at or nearest before `step` if present in `series`."""
    if series is None or not series.points:
        return None
    best: float | None = None
    for pt in series.points:
        if pt.step > step:
            break
        if pt.epoch is not None:
            best = pt.epoch
    return best
