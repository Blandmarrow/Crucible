"""Loss-log parsing (downsampling and checkpoint windowed statistics live in
`loss_stats.py` and are re-exported here).

Supports two sources:
- AI-Toolkit's native `loss_log.db` (WAL-mode SQLite opened read-only via URI
  `?mode=ro`; SQLite does not modify `loss_log.db` itself, though opening a WAL
  database may create or update sibling `-shm`/`-wal` files — never delete `-wal`).
- Generic trainer CSV files or CSV text payloads with flexible, case-insensitive
  header aliases and a strict byte-size cap.
"""

from __future__ import annotations

import csv
import io
import math
import sqlite3
from collections.abc import Sequence
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from backend.services.training.loss_stats import (
    _RESERVED_CURVE_KEYS,
    _bucket_average,
    _bucket_slice,
    _normalize_curve_extra_key,
    _point_to_curve_dict,
    checkpoint_loss_stats,
    downsample_loss_curve,
    resolve_epoch_at_step,
    summarize_loss_series,
)
from backend.services.training.types import (
    MAX_CSV_BYTES,
    MAX_EXTRA_METRIC_KEYS,
    SQLITE_INT64_MAX,
    LossPoint,
    LossSeries,
)

_PRIMARY_LOSS_ALIASES = ("loss/loss", "loss", "train_loss")
_LR_ALIASES = ("learning_rate", "lr")
_STEP_ALIASES = ("step", "global_step")
_WALL_TIME_ALIASES = ("wall_time", "timestamp", "time", "elapsed_sec", "elapsed")

__all__ = [
    "_RESERVED_CURVE_KEYS",
    "_bucket_average",
    "_bucket_slice",
    "_extra_metric_tier",
    "_is_extra_loss_key",
    "_is_extra_metric_key",
    "_normalize_curve_extra_key",
    "_parse_wall_time",
    "_point_to_curve_dict",
    "checkpoint_loss_stats",
    "downsample_loss_curve",
    "load_loss_series",
    "parse_aitoolkit_loss_db",
    "parse_loss_csv",
    "resolve_epoch_at_step",
    "summarize_loss_series",
]


def _is_finite_float(val: Any) -> float | None:
    """Coerce `val` to a finite Python float, returning None on invalid/NaN/Inf."""
    if val is None or isinstance(val, bool):
        return None
    try:
        f = float(val)
    except (TypeError, ValueError):
        return None
    return f if math.isfinite(f) else None


def _parse_wall_time(raw: Any) -> float | None:
    """Parse a finite numeric timestamp/elapsed float or ISO-8601 datetime string."""
    if raw is None or isinstance(raw, bool):
        return None
    num = _is_finite_float(raw)
    if num is not None:
        return num
    if not isinstance(raw, str):
        return None
    text = raw.strip()
    if not text:
        return None
    try:
        dt = datetime.fromisoformat(text)
    except ValueError:
        return None
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    ts = dt.timestamp()
    return ts if math.isfinite(ts) else None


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


def _extra_metric_tier(lower_key: str, primary_key: str) -> int | None:
    """Return priority tier (0..3) for an auxiliary metric key, or None if ignored."""
    lower_key = lower_key.lower()
    if (
        lower_key == primary_key.lower()
        or lower_key in _LR_ALIASES
        or lower_key == "epoch"
        or lower_key in _STEP_ALIASES
        or lower_key in _WALL_TIME_ALIASES
        or lower_key in _RESERVED_CURVE_KEYS
        or _normalize_curve_extra_key(lower_key) in _RESERVED_CURVE_KEYS
    ):
        return None
    if lower_key in ("val_loss", "val/loss"):
        return 0
    if lower_key.startswith(("loss/", "loss_", "ema_loss")):
        return 1
    if lower_key.startswith(("grad_norm", "grad/", "grad_")):
        return 2
    if lower_key.startswith(("timestep/", "t_bucket_")):
        return 3
    return None


def _is_extra_metric_key(lower_key: str, primary_key: str) -> bool:
    """Return True if a metric key is an auxiliary telemetry metric worth tracking."""
    return _extra_metric_tier(lower_key, primary_key) is not None


# Backward-compatible alias for any callers importing the pre-T2-3 helper name.
_is_extra_loss_key = _is_extra_metric_key


def _canonical_extra_key(key: str) -> str:
    """Normalize `val/loss` (any case) to `val_loss`, preserving other spellings."""
    return "val_loss" if key.lower() == "val/loss" else key


def _select_capped_extra_keys(
    candidates: Sequence[tuple[str, str, Any]],
    primary_lower: str,
    *,
    max_keys: int = MAX_EXTRA_METRIC_KEYS,
) -> tuple[list[tuple[str, str, str, Any]], str | None]:
    """Filter, tier-sort, and cap auxiliary metric keys deterministically.

    Returns `(selected, truncation_warning)` where each item in `selected` is
    `(lower_key, orig_key, canonical_name, payload)`. Aliases that map to the
    same canonical key (such as `val/loss` and `val_loss`) share one cap slot.
    """
    groups: dict[str, tuple[int, list[tuple[str, str, str, Any]]]] = {}
    for lower_key, orig_key, payload in candidates:
        tier = _extra_metric_tier(lower_key, primary_lower)
        if tier is None:
            continue
        canon = _canonical_extra_key(orig_key)
        canon_lower = canon.lower()
        entry = (lower_key, orig_key, canon, payload)
        if canon_lower not in groups:
            groups[canon_lower] = (tier, [entry])
        else:
            prev_tier, members = groups[canon_lower]
            members.append(entry)
            if tier < prev_tier:
                groups[canon_lower] = (tier, members)

    ordered = sorted(groups.items(), key=lambda kv: (kv[1][0], kv[0]))
    warning: str | None = None
    if len(ordered) > max_keys:
        dropped = len(ordered) - max_keys
        ordered = ordered[:max_keys]
        warning = f"Truncated {dropped} extra metric key(s) beyond the {max_keys}-metric limit"

    selected: list[tuple[str, str, str, Any]] = []
    for _, (_tier, members) in ordered:
        preferred = next((orig for lo, orig, _, _ in members if lo == "val_loss"), None)
        group_canon = preferred if preferred is not None else members[0][2]
        for lower_key, orig_key, _, payload in sorted(members, key=lambda m: m[0]):
            selected.append((lower_key, orig_key, group_canon, payload))
    return selected, warning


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


def _read_db_wall_times(con: sqlite3.Connection, tables: set[str]) -> dict[int, float]:
    """Read finite `steps.wall_time` values keyed by valid 64-bit step, or empty dict."""
    if "steps" not in tables:
        return {}
    step_cols = {
        str(row[1]).lower()
        for row in con.execute("PRAGMA table_info(steps)").fetchall()
        if len(row) > 1 and isinstance(row[1], str)
    }
    if "step" not in step_cols or "wall_time" not in step_cols:
        return {}
    wall_times: dict[int, float] = {}
    for step_raw, wt_raw in con.execute("SELECT step, wall_time FROM steps"):
        if step_raw is None or isinstance(step_raw, bool):
            continue
        try:
            step_int = int(step_raw)
        except (TypeError, ValueError):
            continue
        if step_int < 0 or step_int > SQLITE_INT64_MAX:
            continue
        wt_val = _is_finite_float(wt_raw)
        if wt_val is not None:
            wall_times[step_int] = wt_val
    return wall_times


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
        extra_selected, trunc_warning = _select_capped_extra_keys(
            [(k.lower(), k, k) for k in sorted(raw_keys)],
            primary_lower,
        )
        if trunc_warning:
            warnings.append(trunc_warning)

        selected_keys = [primary_key]
        if lr_key:
            selected_keys.append(lr_key)
        if epoch_key:
            selected_keys.append(epoch_key)
        selected_keys.extend(orig_k for _, orig_k, _, _ in extra_selected)

        wall_times = _read_db_wall_times(con, tables)

        placeholders = ",".join("?" for _ in selected_keys)
        sql = (
            f"SELECT step, key, value_real FROM metrics "
            f"WHERE key IN ({placeholders}) "
            f"ORDER BY step ASC"
        )

        by_step: dict[int, dict[str, float]] = {}
        nonfinite_primary_steps: set[int] = set()
        for step_raw, key, val_raw in con.execute(sql, selected_keys):
            if step_raw is None or isinstance(step_raw, bool):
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
        no_primary_steps = 0
        for step_int in sorted(by_step):
            bucket = by_step[step_int]
            primary_val = bucket.get(primary_key)
            if primary_val is None:
                if step_int not in nonfinite_primary_steps:
                    no_primary_steps += 1
                continue
            extras_map: dict[str, float] = {}
            for lower_k, orig_k, canon_k, _ in extra_selected:
                if orig_k in bucket:
                    if canon_k not in extras_map or lower_k == "val_loss":
                        extras_map[canon_k] = bucket[orig_k]
            points.append(
                LossPoint(
                    step=step_int,
                    loss=primary_val,
                    lr=bucket.get(lr_key) if lr_key else None,
                    epoch=bucket.get(epoch_key) if epoch_key else None,
                    extras=extras_map or None,
                    wall_time=wall_times.get(step_int),
                )
            )

        _append_loss_anomaly_warnings(warnings, nonfinite_primary_steps, points)
        if no_primary_steps:
            warnings.append(f"{no_primary_steps} step(s) had no primary loss")

        metric_keys: list[str] = [primary_key]
        if lr_key:
            metric_keys.append(lr_key)
        if epoch_key:
            metric_keys.append(epoch_key)
        for _, _, canon_k, _ in extra_selected:
            if canon_k not in metric_keys:
                metric_keys.append(canon_k)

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
    - Optional columns: `lr` / `learning_rate`, `epoch`, timestamp/elapsed
      (`wall_time`, `timestamp`, `time`, `elapsed_sec`, `elapsed`), `val_loss` /
      `val/loss`, and widened auxiliary telemetry metrics capped at 16 keys.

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
    wall_time_entry = next(
        (index_by_lower[a] for a in _WALL_TIME_ALIASES if a in index_by_lower), None
    )

    extra_selected, trunc_warning = _select_capped_extra_keys(
        [(lower, orig_name, idx) for lower, (idx, orig_name) in sorted(index_by_lower.items())],
        primary_lower,
    )

    warnings: list[str] = []
    if trunc_warning:
        warnings.append(trunc_warning)
    skipped_rows = 0
    nonfinite_steps: set[int] = set()
    primary_by_step: dict[int, tuple[float, float | None, float | None, float | None]] = {}
    extras_by_step: dict[int, dict[str, float]] = {}
    blank_row_counts: dict[int, int] = {}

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

            row_extras: dict[str, float] = {}
            for lower_k, _, canon_name, idx in extra_selected:
                if idx < len(row):
                    v = _is_finite_float(row[idx].strip())
                    if v is not None and (canon_name not in row_extras or lower_k == "val_loss"):
                        row_extras[canon_name] = v

            raw_primary = row[primary_idx].strip()
            if not raw_primary:
                blank_row_counts[step_val] = blank_row_counts.get(step_val, 0) + 1
                if row_extras:
                    extras_by_step.setdefault(step_val, {}).update(row_extras)
                continue

            loss_val, is_nonfinite = _classify_float(raw_primary)
            if is_nonfinite:
                nonfinite_steps.add(step_val)
                primary_by_step.pop(step_val, None)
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
            wall_time_val = (
                _parse_wall_time(row[wall_time_entry[0]])
                if wall_time_entry is not None and wall_time_entry[0] < len(row)
                else None
            )

            primary_by_step[step_val] = (loss_val, lr_val, epoch_val, wall_time_val)
            if row_extras:
                extras_by_step.setdefault(step_val, {}).update(row_extras)
    except csv.Error as exc:
        raise ValueError("Invalid CSV formatting in loss file") from exc

    points = tuple(
        LossPoint(
            step=step_val,
            loss=loss_val,
            lr=lr_val,
            epoch=epoch_val,
            extras=extras_by_step.get(step_val) or None,
            wall_time=wall_time_val,
        )
        for step_val, (loss_val, lr_val, epoch_val, wall_time_val) in sorted(
            primary_by_step.items()
        )
    )
    _append_loss_anomaly_warnings(warnings, nonfinite_steps, points)
    no_primary_rows = sum(
        count
        for step_val, count in blank_row_counts.items()
        if step_val not in primary_by_step and step_val not in nonfinite_steps
    )
    if no_primary_rows:
        warnings.append(f"{no_primary_rows} row(s) had no primary loss")
    if skipped_rows:
        warnings.append(f"Skipped {skipped_rows} malformed or non-numeric CSV row(s)")

    metric_keys: list[str] = [primary_name]
    if lr_entry is not None:
        metric_keys.append(lr_entry[1])
    if epoch_entry is not None:
        metric_keys.append(epoch_entry[1])
    for _, _, canon_name, _ in extra_selected:
        if canon_name not in metric_keys:
            metric_keys.append(canon_name)

    return LossSeries(
        source="csv",
        points=points,
        metric_keys=tuple(metric_keys),
        warnings=tuple(warnings),
    )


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
