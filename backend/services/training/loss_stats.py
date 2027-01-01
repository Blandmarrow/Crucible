"""Loss-series downsampling, summary, and checkpoint windowed statistics."""

from __future__ import annotations

import bisect
import math
import statistics
from collections.abc import Mapping, Sequence
from typing import Any

from backend.services.training.types import (
    CHECKPOINT_LOSS_WINDOW,
    LOSS_CURVE_MAX_POINTS,
    PAUSE_GAP_CAP_SEC,
    LossPoint,
    LossSeries,
)

_RESERVED_CURVE_KEYS = frozenset({"step", "loss", "lr", "epoch", "loss_std", "elapsed_sec"})

# UTC unix timestamp bounds [2000-01-01T00:00:00Z, 2100-01-01T00:00:00Z].
_UNIX_EPOCH_MIN = 946684800.0
_UNIX_EPOCH_MAX = 4102444800.0
_RECENT_PACE_WINDOW = 50
_PAUSE_RATE_MULTIPLIER = 3.0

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


def _is_valid_wall_time(wt: float | None) -> bool:
    return wt is not None and not isinstance(wt, bool) and math.isfinite(wt)


def _compute_wall_time_telemetry(
    ordered: Sequence[LossPoint],
) -> tuple[dict[int, float], float | None, float | None, bool]:
    """Compute pause-clamped cumulative `elapsed_sec` per step and windowed step pace.

    An interval is treated as a pause only when `dt > PAUSE_GAP_CAP_SEC` AND
    either its per-step rate exceeds `PAUSE_GAP_CAP_SEC` or exceeds 3x the run's
    usual rate. Whole-second zero-delta intervals (`dt == 0`) are included in
    the step denominator so coarse timestamps do not skew the pace.
    """
    timed: list[tuple[int, float]] = []
    for p in ordered:
        if _is_valid_wall_time(p.wall_time):
            assert p.wall_time is not None
            timed.append((p.step, p.wall_time))

    if not timed:
        return {}, None, None, False

    raw_intervals: list[tuple[int, int, float]] = []
    for (prev_step, prev_wt), (step, wt) in zip(timed, timed[1:]):
        dstep = step - prev_step
        dt = wt - prev_wt
        if dstep > 0 and dt >= 0:
            raw_intervals.append((step, dstep, dt))

    has_positive_delta = any(dt > 0 for _, _, dt in raw_intervals)
    if not has_positive_delta:
        return {step: 0.0 for step, _ in timed}, None, None, False

    short_dt = sum(dt for _, _, dt in raw_intervals if dt <= PAUSE_GAP_CAP_SEC)
    short_steps = sum(dstep for _, dstep, dt in raw_intervals if dt <= PAUSE_GAP_CAP_SEC)
    baseline_rate: float | None
    if short_dt > 0 and short_steps > 0:
        baseline_rate = short_dt / short_steps
    else:
        plausible_rates = [
            dt / dstep
            for _, dstep, dt in raw_intervals
            if dt > 0 and (dt / dstep) <= PAUSE_GAP_CAP_SEC
        ]
        baseline_rate = statistics.median(plausible_rates) if plausible_rates else None

    def _is_pause(dstep: int, dt: float) -> bool:
        if dt <= PAUSE_GAP_CAP_SEC:
            return False
        rate = dt / dstep
        if rate > PAUSE_GAP_CAP_SEC or baseline_rate is None:
            return True
        return rate > baseline_rate * _PAUSE_RATE_MULTIPLIER

    elapsed_by_step: dict[int, float] = {timed[0][0]: 0.0}
    non_pause: list[tuple[int, float]] = []
    cumulative = 0.0
    for (prev_step, prev_wt), (step, wt) in zip(timed, timed[1:]):
        dstep = step - prev_step
        dt = wt - prev_wt
        if dstep > 0 and dt >= 0:
            if _is_pause(dstep, dt):
                cumulative += PAUSE_GAP_CAP_SEC
            else:
                cumulative += dt
                non_pause.append((dstep, dt))
        elapsed_by_step[step] = cumulative

    overall_pace: float | None = None
    recent_pace: float | None = None
    if non_pause:
        total_dt = sum(dt for _, dt in non_pause)
        total_dstep = sum(dstep for dstep, _ in non_pause)
        if total_dt > 0 and total_dstep > 0:
            overall_pace = total_dt / total_dstep
            recent_slice = non_pause[-_RECENT_PACE_WINDOW:]
            recent_dt = sum(dt for _, dt in recent_slice)
            recent_dstep = sum(dstep for dstep, _ in recent_slice)
            recent_pace = (
                recent_dt / recent_dstep
                if recent_dt > 0 and recent_dstep > 0
                else overall_pace
            )

    return elapsed_by_step, overall_pace, recent_pace, True


def _point_to_curve_dict(
    point: LossPoint,
    elapsed_sec: float | None = None,
) -> dict[str, Any]:
    """Serialize one `LossPoint` into the JSON dict shape used by `loss_curve_json`."""
    out: dict[str, Any] = {"step": point.step, "loss": point.loss}
    if elapsed_sec is not None:
        out["elapsed_sec"] = elapsed_sec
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


def _bucket_average(
    bucket: Sequence[LossPoint],
    elapsed_by_step: Mapping[int, float] | None = None,
) -> dict[str, Any]:
    """Aggregate one contiguous slice of `LossPoint`s into a single curve point."""
    n = len(bucket)
    mid_step = bucket[n // 2].step
    mean_loss = sum(p.loss for p in bucket) / n
    out: dict[str, Any] = {
        "step": mid_step,
        "loss": mean_loss,
    }
    if n >= 2:
        out["loss_std"] = math.sqrt(sum((p.loss - mean_loss) ** 2 for p in bucket) / n)
    if elapsed_by_step is not None:
        elapseds = [elapsed_by_step[p.step] for p in bucket if p.step in elapsed_by_step]
        if elapseds:
            out["elapsed_sec"] = sum(elapseds) / len(elapseds)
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


def _bucket_slice(
    segment: Sequence[LossPoint],
    count: int,
    elapsed_by_step: Mapping[int, float] | None = None,
) -> list[dict[str, Any]]:
    """Split `segment` into up to `count` evenly sized contiguous buckets."""
    n = len(segment)
    if n == 0 or count <= 0:
        return []
    if n <= count:
        return [
            _point_to_curve_dict(
                p,
                elapsed_sec=elapsed_by_step.get(p.step) if elapsed_by_step is not None else None,
            )
            for p in segment
        ]

    result: list[dict[str, Any]] = []
    for i in range(count):
        start = (i * n) // count
        end = ((i + 1) * n) // count
        if end > start:
            result.append(_bucket_average(segment[start:end], elapsed_by_step=elapsed_by_step))
    return result


def downsample_loss_curve(
    points: Sequence[LossPoint],
    max_points: int = LOSS_CURVE_MAX_POINTS,
) -> list[dict[str, Any]]:
    """Downsample a loss series to at most `max_points` bucket-averaged dicts.

    Preserves the exact first step and exact last step while partitioning
    interior points into uniform buckets with population `loss_std` on
    multi-point buckets, keeping output steps monotonically ordered.
    """
    if not points or max_points <= 0:
        return []

    ordered = sorted(points, key=lambda p: p.step)
    elapsed_map, _, _, has_positive_delta = _compute_wall_time_telemetry(ordered)
    elapsed_lookup = elapsed_map if has_positive_delta else None

    def _pt(point: LossPoint) -> dict[str, Any]:
        return _point_to_curve_dict(
            point,
            elapsed_sec=elapsed_lookup.get(point.step) if elapsed_lookup is not None else None,
        )

    n = len(ordered)
    if n <= max_points:
        return [_pt(p) for p in ordered]
    if max_points == 1:
        return [_pt(ordered[0])]
    if max_points == 2:
        return [_pt(ordered[0]), _pt(ordered[-1])]

    return [
        _pt(ordered[0]),
        *_bucket_slice(ordered[1:-1], max_points - 2, elapsed_by_step=elapsed_lookup),
        _pt(ordered[-1]),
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
    summary: dict[str, Any] = {
        "source": series.source,
        "total_steps": len(ordered),
        "first_step": ordered[0].step,
        "last_step": ordered[-1].step,
        "min_loss": min_pt.loss,
        "min_loss_step": min_pt.step,
        "final_loss": ordered[-1].loss,
        "metric_keys": list(series.metric_keys),
    }

    elapsed_map, overall_pace, recent_pace, has_positive_delta = _compute_wall_time_telemetry(
        ordered
    )
    if has_positive_delta:
        timed_steps = [p.step for p in ordered if p.step in elapsed_map]
        if timed_steps:
            summary["elapsed_sec"] = elapsed_map[timed_steps[-1]]
        if overall_pace is not None:
            summary["sec_per_step_median"] = overall_pace
        if recent_pace is not None:
            summary["sec_per_step_recent"] = recent_pace

    timed_wts = [p.wall_time for p in ordered if _is_valid_wall_time(p.wall_time)]
    if timed_wts:
        first_wt = timed_wts[0]
        last_wt = timed_wts[-1]
        assert first_wt is not None and last_wt is not None
        if _UNIX_EPOCH_MIN <= first_wt <= _UNIX_EPOCH_MAX:
            summary["started_at_unix"] = first_wt
        if _UNIX_EPOCH_MIN <= last_wt <= _UNIX_EPOCH_MAX:
            summary["last_step_at_unix"] = last_wt

    return summary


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
