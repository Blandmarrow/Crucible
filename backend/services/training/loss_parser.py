"""Loss-log parsing, downsampling, and checkpoint windowed statistics.

Supports two sources:
- AI-Toolkit's native `loss_log.db` (WAL-mode SQLite opened read-only via URI
  `?mode=ro`; SQLite does not modify `loss_log.db` itself, though opening a WAL
  database may create or update sibling `-shm`/`-wal` files — never delete `-wal`).
- Generic trainer CSV files or CSV text payloads with flexible, case-insensitive
  header aliases and a strict byte-size cap.
"""

from __future__ import annotations

import bisect
import csv
import io
import math
import sqlite3
from collections.abc import Sequence
from pathlib import Path
from typing import Any

from backend.services.training.types import (
    CHECKPOINT_LOSS_WINDOW,
    LOSS_CURVE_MAX_POINTS,
    MAX_CSV_BYTES,
    SQLITE_INT64_MAX,
    LossPoint,
    LossSeries,
)

_PRIMARY_LOSS_ALIASES = ("loss/loss", "loss", "train_loss")
_LR_ALIASES = ("learning_rate", "lr")
_STEP_ALIASES = ("step", "global_step")
_RESERVED_CURVE_KEYS = frozenset({"step", "loss", "lr", "epoch"})


def _is_finite_float(val: Any) -> float | None:
    """Coerce `val` to a finite Python float, returning None on invalid/NaN/Inf."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _parse_step_int(raw: Any) -> int | None:
    """Parse a non-negative 64-bit integer step from CSV text (accepts integer floats like `100.0`)."""
    if raw is None or isinstance(raw, bool):
        return None
    text = str(raw).strip()
    if not text:
        return None
    parsed: int | None = None
    try:
        parsed = int(text)
    except ValueError:
        try:
            f = float(text)
        except ValueError:
            return None
        if math.isfinite(f) and f.is_integer():
            parsed = int(f)
    if parsed is None or parsed < 0 or parsed > SQLITE_INT64_MAX:
        return None
    return parsed


def _classify_float(raw: str) -> tuple[float | None, bool]:
    """Return `(finite_float, is_nonfinite)` for a CSV numeric cell."""
    text = raw.strip()
    if not text:
        return (None, False)
    try:
        val = float(text)
    except (TypeError, ValueError):
        return (None, False)
    if math.isfinite(val):
        return (val, False)
    return (None, True)


def _is_extra_loss_key(lower_key: str, primary_key: str) -> bool:
    """Return True if a metric key is an auxiliary loss metric worth tracking."""
    if lower_key == primary_key:
        return False
    return (
        lower_key in ("val_loss", "val/loss")
        or lower_key.startswith("loss/")
        or lower_key.startswith("loss_")
    )


def _canonical_extra_key(key: str) -> str:
    """Normalize `val/loss` (any case) to `val_loss`, preserving other spellings."""
    return "val_loss" if key.lower() == "val/loss" else key


def _append_loss_anomaly_warnings(
    warnings: list[str],
    nonfinite_steps: set[int],
    points: Sequence[LossPoint],
) -> None:
    """Append distinct warnings for NaN/non-finite and exact-zero primary loss values."""
    if nonfinite_steps:
        first_nf = min(nonfinite_steps)
        warnings.append(
            f"Loss became NaN/non-finite at step {first_nf} ({len(nonfinite_steps)} step(s) skipped)"
        )
    zero_steps = [p.step for p in points if p.loss == 0.0]
    if zero_steps:
        warnings.append(
            f"Loss reached exact 0.0 at step {zero_steps[0]} ({len(zero_steps)} step(s)); "
            "trainer may log 0.0 when loss becomes non-finite"
        )


def _sqlite_ro_uri(db_path: Path) -> str:
    """Build a SQLite read-only URI (`file:...?mode=ro`) safe for local and UNC paths."""
    uri = db_path.resolve().as_uri()
    # SQLite URI filenames require an empty authority (`file:////server/share/...`)
    # for UNC paths; `Path.as_uri()` emits `file://server/share/...`, which SQLite
    # rejects with `invalid uri authority`.
    if uri.startswith("file://") and not uri.startswith("file:///"):
        uri = "file:////" + uri[len("file://"):]
    return f"{uri}?mode=ro"


def parse_aitoolkit_loss_db(db_path: Path) -> LossSeries | None:
    """Read loss metrics from AI-Toolkit's `loss_log.db` in read-only URI mode.

    Returns None if `db_path` does not exist. If the DB is corrupt, locked, or
    missing expected tables, returns an empty `LossSeries` carrying a warning
    instead of crashing import or sync.
    """
    if not db_path.is_file():
        return None

    warnings: list[str] = []
    con: sqlite3.Connection | None = None
    try:
        uri = _sqlite_ro_uri(db_path)
        con = sqlite3.connect(uri, uri=True, timeout=5.0)
        tables = {
            row[0]
            for row in con.execute(
                "SELECT name FROM sqlite_master WHERE type='table'"
            ).fetchall()
        }
        if "metrics" not in tables:
            return LossSeries(
                source="aitoolkit_db",
                points=(),
                metric_keys=(),
                warnings=("loss_log.db is missing the 'metrics' table",),
            )

        if "metric_keys" in tables:
            raw_keys = [
                row[0]
                for row in con.execute("SELECT key FROM metric_keys").fetchall()
                if isinstance(row[0], str)
            ]
        else:
            raw_keys = [
                row[0]
                for row in con.execute("SELECT DISTINCT key FROM metrics").fetchall()
                if isinstance(row[0], str)
            ]

        key_by_lower = {k.lower(): k for k in raw_keys}
        primary_key: str | None = None
        for alias in _PRIMARY_LOSS_ALIASES:
            if alias in key_by_lower:
                primary_key = key_by_lower[alias]
                break
        if primary_key is None:
            for k in sorted(raw_keys):
                if k.lower().startswith(("loss/", "loss_")):
                    primary_key = k
                    break

        if primary_key is None:
            return LossSeries(
                source="aitoolkit_db",
                points=(),
                metric_keys=(),
                warnings=("loss_log.db contains no recognized loss metric key",),
            )

        lr_key = next((key_by_lower[a] for a in _LR_ALIASES if a in key_by_lower), None)
        epoch_key = key_by_lower.get("epoch")
        primary_lower = primary_key.lower()
        extra_keys = sorted(
            k for k in raw_keys if _is_extra_loss_key(k.lower(), primary_lower)
        )

        selected_keys = [primary_key]
        if lr_key:
            selected_keys.append(lr_key)
        if epoch_key:
            selected_keys.append(epoch_key)
        selected_keys.extend(extra_keys)

        placeholders = ",".join("?" for _ in selected_keys)
        sql = (
            f"SELECT step, key, value_real FROM metrics "
            f"WHERE key IN ({placeholders}) "
            f"ORDER BY step ASC"
        )

        by_step: dict[int, dict[str, float]] = {}
        nonfinite_primary_steps: set[int] = set()
        for step_raw, key, val_raw in con.execute(sql, selected_keys):
            if step_raw is None:
                continue
            try:
                step_int = int(step_raw)
            except (TypeError, ValueError):
                continue
            if step_int < 0 or step_int > SQLITE_INT64_MAX:
                continue
            val = _is_finite_float(val_raw)
            if key == primary_key:
                if val is None:
                    nonfinite_primary_steps.add(step_int)
                    continue
                nonfinite_primary_steps.discard(step_int)
                by_step.setdefault(step_int, {})[key] = val
            elif val is not None:
                by_step.setdefault(step_int, {})[key] = val

        points: list[LossPoint] = []
        for step_int in sorted(by_step):
            bucket = by_step[step_int]
            primary_val = bucket.get(primary_key)
            if primary_val is None:
                continue
            extras_map: dict[str, float] = {}
            for k in extra_keys:
                if k in bucket:
                    canon = _canonical_extra_key(k)
                    if canon not in extras_map or k.lower() == "val_loss":
                        extras_map[canon] = bucket[k]
            points.append(
                LossPoint(
                    step=step_int,
                    loss=primary_val,
                    lr=bucket.get(lr_key) if lr_key else None,
                    epoch=bucket.get(epoch_key) if epoch_key else None,
                    extras=extras_map or None,
                )
            )

        _append_loss_anomaly_warnings(warnings, nonfinite_primary_steps, points)

        metric_keys: list[str] = [primary_key]
        if lr_key:
            metric_keys.append(lr_key)
        if epoch_key:
            metric_keys.append(epoch_key)
        for k in extra_keys:
            canon = _canonical_extra_key(k)
            if canon not in metric_keys:
                metric_keys.append(canon)

        return LossSeries(
            source="aitoolkit_db",
            points=tuple(points),
            metric_keys=tuple(metric_keys),
            warnings=tuple(warnings),
        )
    except (sqlite3.Error, OSError) as exc:
        return LossSeries(
            source="aitoolkit_db",
            points=(),
            metric_keys=(),
            warnings=(f"Failed to read loss_log.db: {exc}",),
        )
    finally:
        if con is not None:
            try:
                con.close()
            except sqlite3.Error:
                pass


def parse_loss_csv(source: Path | str, *, max_bytes: int = MAX_CSV_BYTES) -> LossSeries:
    """Parse a training loss CSV from a file `Path` or raw CSV `str`.

    Header matching is case-insensitive and whitespace-trimmed:
    - Required step column: `step` (or `global_step`)
    - Required primary loss column: `loss/loss`, `loss`, or `train_loss`
    - Optional columns: `lr` / `learning_rate`, `epoch`, `val_loss`, and any
      extra `loss/*` or `loss_*` columns.

    Raises `ValueError` if `source` exceeds `max_bytes`, is empty, or lacks
    the required step/loss columns.
    """
    if isinstance(source, Path):
        if not source.is_file():
            raise ValueError(f"Loss CSV file not found: {source}")
        size = source.stat().st_size
        if size > max_bytes:
            raise ValueError(
                f"Loss CSV exceeds maximum allowed size ({size} > {max_bytes} bytes)"
            )
        try:
            text = source.read_text(encoding="utf-8-sig")
        except UnicodeDecodeError as exc:
            raise ValueError(f"Loss CSV file '{source.name}' is not valid UTF-8") from exc
    else:
        raw_bytes = len(source.encode("utf-8"))
        if raw_bytes > max_bytes:
            raise ValueError(
                f"Loss CSV text exceeds maximum allowed size ({raw_bytes} > {max_bytes} bytes)"
            )
        text = source.lstrip("\ufeff")

    reader = csv.reader(io.StringIO(text))
    try:
        header_row = next(reader, None)
    except csv.Error as exc:
        raise ValueError("Invalid CSV formatting in loss file") from exc
    if not header_row:
        raise ValueError("Loss CSV is empty (no header row)")

    cleaned_headers = [h.strip() for h in header_row]
    index_by_lower: dict[str, tuple[int, str]] = {}
    for idx, name in enumerate(cleaned_headers):
        lower = name.lower()
        if lower and lower not in index_by_lower:
            index_by_lower[lower] = (idx, name)

    step_entry = next((index_by_lower[a] for a in _STEP_ALIASES if a in index_by_lower), None)
    primary_entry = next(
        (index_by_lower[a] for a in _PRIMARY_LOSS_ALIASES if a in index_by_lower), None
    )

    missing: list[str] = []
    if step_entry is None:
        missing.append("'step'")
    if primary_entry is None:
        missing.append("'loss' (or 'loss/loss' / 'train_loss')")
    if missing:
        raise ValueError(f"Loss CSV missing required column(s): {', '.join(missing)}")

    assert step_entry is not None and primary_entry is not None
    step_idx, _ = step_entry
    primary_idx, primary_name = primary_entry
    primary_lower = primary_name.lower()

    lr_entry = next((index_by_lower[a] for a in _LR_ALIASES if a in index_by_lower), None)
    epoch_entry = index_by_lower.get("epoch")

    extra_entries: list[tuple[int, str, str]] = []
    for lower, (idx, orig_name) in sorted(index_by_lower.items()):
        if _is_extra_loss_key(lower, primary_lower):
            extra_entries.append((idx, lower, _canonical_extra_key(orig_name)))

    warnings: list[str] = []
    skipped_rows = 0
    nonfinite_steps: set[int] = set()
    by_step: dict[int, LossPoint] = {}

    try:
        for row in reader:
            if not row or not any(cell.strip() for cell in row):
                continue
            if step_idx >= len(row) or primary_idx >= len(row):
                skipped_rows += 1
                continue
            step_val = _parse_step_int(row[step_idx])
            if step_val is None:
                skipped_rows += 1
                continue
            loss_val, is_nonfinite = _classify_float(row[primary_idx])
            if is_nonfinite:
                nonfinite_steps.add(step_val)
                by_step.pop(step_val, None)
                continue
            if loss_val is None:
                skipped_rows += 1
                continue
            nonfinite_steps.discard(step_val)

            lr_val = (
                _is_finite_float(row[lr_entry[0]].strip())
                if lr_entry is not None and lr_entry[0] < len(row)
                else None
            )
            epoch_val = (
                _is_finite_float(row[epoch_entry[0]].strip())
                if epoch_entry is not None and epoch_entry[0] < len(row)
                else None
            )

            extras: dict[str, float] = {}
            for idx, lower, canon_name in extra_entries:
                if idx < len(row):
                    v = _is_finite_float(row[idx].strip())
                    if v is not None and (canon_name not in extras or lower == "val_loss"):
                        extras[canon_name] = v

            by_step[step_val] = LossPoint(
                step=step_val,
                loss=loss_val,
                lr=lr_val,
                epoch=epoch_val,
                extras=extras or None,
            )
    except csv.Error as exc:
        raise ValueError("Invalid CSV formatting in loss file") from exc

    points = tuple(by_step[s] for s in sorted(by_step))
    _append_loss_anomaly_warnings(warnings, nonfinite_steps, points)
    if skipped_rows:
        warnings.append(f"Skipped {skipped_rows} malformed or non-numeric CSV row(s)")

    metric_keys: list[str] = [primary_name]
    if lr_entry is not None:
        metric_keys.append(lr_entry[1])
    if epoch_entry is not None:
        metric_keys.append(epoch_entry[1])
    for _, _, canon_name in extra_entries:
        if canon_name not in metric_keys:
            metric_keys.append(canon_name)

    return LossSeries(
        source="csv",
        points=points,
        metric_keys=tuple(metric_keys),
        warnings=tuple(warnings),
    )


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


def load_loss_series(
    source_dir: Path,
    *,
    loss_csv_path: str | Path | None = None,
    loss_csv_text: str | None = None,
    try_aitoolkit_db: bool = False,
) -> LossSeries | None:
    """Load loss series from explicit CSV override, or `loss_log.db` for AI-Toolkit."""
    if loss_csv_text is not None and loss_csv_text.strip():
        return parse_loss_csv(loss_csv_text)
    if loss_csv_path is not None and str(loss_csv_path).strip():
        return parse_loss_csv(Path(loss_csv_path))
    if try_aitoolkit_db:
        return parse_aitoolkit_loss_db(source_dir / "loss_log.db")
    return None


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
