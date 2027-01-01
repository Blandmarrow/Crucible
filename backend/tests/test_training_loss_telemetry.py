"""Torch-free tests for M14.1 Batch 2 loss telemetry (T2-1, T2-2, T2-3, Finding 2)."""

from __future__ import annotations

import math
import sqlite3
from datetime import datetime, timezone
from pathlib import Path

import pytest

from backend.services.training.loss_parser import (
    _RESERVED_CURVE_KEYS,
    _bucket_average,
    _extra_metric_tier,
    _parse_wall_time,
    _point_to_curve_dict,
    checkpoint_loss_stats,
    downsample_loss_curve,
    parse_aitoolkit_loss_db,
    parse_loss_csv,
    summarize_loss_series,
)
from backend.services.training.types import (
    MAX_EXTRA_METRIC_KEYS,
    PAUSE_GAP_CAP_SEC,
    LossPoint,
    LossSeries,
)


def _create_db(
    db_path: Path,
    *,
    metric_rows: list[tuple[int, str, float | None]],
    step_rows: list[tuple[int, float | None]] | None = None,
    include_steps_table: bool = True,
    include_wall_time_col: bool = True,
) -> None:
    con = sqlite3.connect(str(db_path))
    try:
        if include_steps_table:
            if include_wall_time_col:
                con.execute("CREATE TABLE steps (step INTEGER PRIMARY KEY, wall_time REAL)")
            else:
                con.execute("CREATE TABLE steps (step INTEGER PRIMARY KEY)")
        con.execute(
            "CREATE TABLE metric_keys ("
            "key TEXT PRIMARY KEY, first_seen_step INTEGER, last_seen_step INTEGER)"
        )
        con.execute(
            "CREATE TABLE metrics ("
            "step INTEGER NOT NULL, key TEXT NOT NULL, value_real REAL, value_text TEXT, "
            "PRIMARY KEY (step, key))"
        )
        if include_steps_table and step_rows is not None:
            for step, wt in step_rows:
                if include_wall_time_col:
                    con.execute("INSERT INTO steps (step, wall_time) VALUES (?, ?)", (step, wt))
                else:
                    con.execute("INSERT INTO steps (step) VALUES (?)", (step,))
        seen_keys: dict[str, tuple[int, int]] = {}
        for step, key, val in metric_rows:
            con.execute(
                "INSERT INTO metrics (step, key, value_real, value_text) VALUES (?, ?, ?, NULL)",
                (step, key, val),
            )
            lo, hi = seen_keys.get(key, (step, step))
            seen_keys[key] = (min(lo, step), max(hi, step))
        for key, (lo, hi) in seen_keys.items():
            con.execute(
                "INSERT INTO metric_keys (key, first_seen_step, last_seen_step) VALUES (?, ?, ?)",
                (key, lo, hi),
            )
        con.commit()
    finally:
        con.close()


# ── T2-1: wall_time parsing, elapsed_sec, pace, and UTC unix bounds ──────────


def test_aitoolkit_db_reads_steps_wall_time_and_computes_summary_and_curve_elapsed(
    tmp_path: Path,
):
    base_ts = 1_750_000_000.0  # 2025 UTC (inside [2000, 2100])
    step_rows = [(step, base_ts + (step - 1) * 2.5) for step in range(1, 201)]
    metric_rows = [(step, "loss/loss", 0.6 - step * 0.001) for step in range(1, 201)]
    db_path = tmp_path / "loss_log.db"
    _create_db(db_path, metric_rows=metric_rows, step_rows=step_rows)

    series = parse_aitoolkit_loss_db(db_path)
    assert series is not None
    assert len(series.points) == 200
    assert series.points[0].wall_time == pytest.approx(base_ts)
    assert series.points[-1].wall_time == pytest.approx(base_ts + 199 * 2.5)

    summary = summarize_loss_series(series)
    assert summary["first_step"] == 1
    assert summary["last_step"] == 200
    assert summary["total_steps"] == 200
    assert summary["elapsed_sec"] == pytest.approx(199 * 2.5)
    assert summary["sec_per_step_median"] == pytest.approx(2.5)
    assert summary["sec_per_step_recent"] == pytest.approx(2.5)
    assert summary["started_at_unix"] == pytest.approx(base_ts)
    assert summary["last_step_at_unix"] == pytest.approx(base_ts + 199 * 2.5)

    curve = downsample_loss_curve(series.points, max_points=40)
    assert len(curve) == 40
    assert curve[0]["elapsed_sec"] == pytest.approx(0.0)
    assert curve[-1]["elapsed_sec"] == pytest.approx(199 * 2.5)
    elapseds = [p["elapsed_sec"] for p in curve]
    assert elapseds == sorted(elapseds)


def test_aitoolkit_db_missing_steps_table_or_wall_time_column_graceful_none(tmp_path: Path):
    metric_rows = [(10, "loss/loss", 0.5), (20, "loss/loss", 0.4)]

    # 1. Missing `steps` table entirely.
    no_steps_db = tmp_path / "no_steps.db"
    _create_db(no_steps_db, metric_rows=metric_rows, include_steps_table=False)
    s1 = parse_aitoolkit_loss_db(no_steps_db)
    assert s1 is not None
    assert [p.wall_time for p in s1.points] == [None, None]
    assert s1.warnings == ()

    # 2. `steps` table exists without `wall_time` column.
    no_col_db = tmp_path / "no_col.db"
    _create_db(
        no_col_db,
        metric_rows=metric_rows,
        step_rows=[(10, None), (20, None)],
        include_steps_table=True,
        include_wall_time_col=False,
    )
    s2 = parse_aitoolkit_loss_db(no_col_db)
    assert s2 is not None
    assert [p.wall_time for p in s2.points] == [None, None]
    assert s2.warnings == ()

    # 3. NULL / non-finite wall_time rows in `steps` gracefully become None.
    partial_db = tmp_path / "partial_wt.db"
    _create_db(
        partial_db,
        metric_rows=metric_rows,
        step_rows=[(10, None), (20, float("inf"))],
    )
    s3 = parse_aitoolkit_loss_db(partial_db)
    assert s3 is not None
    assert [p.wall_time for p in s3.points] == [None, None]


@pytest.mark.parametrize(
    "header",
    ["wall_time", "Wall_Time", "timestamp", "TIME", "elapsed_sec", "Elapsed"],
)
def test_loss_csv_wall_time_header_aliases_numeric_and_iso8601(header: str):
    # Numeric elapsed / unix seconds.
    csv_num = f"step,loss,{header}\n10,0.5,0.0\n20,0.4,25.0\n30,0.3,invalid_ts\n"
    s_num = parse_loss_csv(csv_num)
    assert [p.step for p in s_num.points] == [10, 20, 30]
    assert s_num.points[0].wall_time == pytest.approx(0.0)
    assert s_num.points[1].wall_time == pytest.approx(25.0)
    assert s_num.points[2].wall_time is None
    assert header not in s_num.metric_keys

    # ISO-8601 strings (Z suffix, explicit offset, and naive UTC).
    csv_iso = (
        f"step,loss,{header}\n"
        "10,0.5,2026-01-15T10:00:00Z\n"
        "20,0.4,2026-01-15T12:00:30+02:00\n"
        "30,0.3,2026-01-15 10:01:00\n"
    )
    s_iso = parse_loss_csv(csv_iso)
    t0 = datetime(2026, 1, 15, 10, 0, 0, tzinfo=timezone.utc).timestamp()
    assert s_iso.points[0].wall_time == pytest.approx(t0)
    assert s_iso.points[1].wall_time == pytest.approx(t0 + 30.0)
    assert s_iso.points[2].wall_time == pytest.approx(t0 + 60.0)

    summary = summarize_loss_series(s_iso)
    assert summary["elapsed_sec"] == pytest.approx(60.0)
    assert summary["sec_per_step_median"] == pytest.approx(3.0)
    assert summary["started_at_unix"] == pytest.approx(t0)
    assert summary["last_step_at_unix"] == pytest.approx(t0 + 60.0)


def test_parse_wall_time_rejects_booleans_and_nonfinite():
    assert _parse_wall_time(True) is None
    assert _parse_wall_time(False) is None
    assert _parse_wall_time("NaN") is None
    assert _parse_wall_time("inf") is None
    assert _parse_wall_time("") is None
    assert _parse_wall_time("not-a-timestamp") is None


def test_wall_time_pause_clamping_nonpositive_deltas_and_recent_window():
    assert PAUSE_GAP_CAP_SEC == 1800.0

    # 1. Pause > 1800s clamps elapsed_sec and is excluded from step rates;
    #    zero-dt steps count toward the step denominator, negative dt is skipped,
    #    and exact dt == 1800s IS included in rates.
    pts_pause = [
        LossPoint(step=1, loss=0.5, wall_time=100.0),
        LossPoint(step=2, loss=0.4, wall_time=102.0),  # dt=2, dstep=1
        LossPoint(step=3, loss=0.35, wall_time=102.0),  # dt=0, dstep=1 -> counted in denominator
        LossPoint(step=4, loss=0.33, wall_time=90.0),  # dt=-12 -> skipped
        LossPoint(step=5, loss=0.31, wall_time=92.0),  # dt=2, dstep=1
        LossPoint(step=6, loss=0.30, wall_time=92.0 + 7200.0),  # 2h pause -> +1800, excluded from pace
        LossPoint(step=7, loss=0.29, wall_time=92.0 + 7202.0),  # dt=2, dstep=1
    ]
    summary = summarize_loss_series(LossSeries("csv", tuple(pts_pause), ("loss",)))
    assert summary["elapsed_sec"] == pytest.approx(2.0 + 2.0 + 1800.0 + 2.0)
    # 4 non-pause steps (2+0+2+2 = 6s across 4 steps -> 1.5 s/step)
    assert summary["sec_per_step_median"] == pytest.approx(1.5)
    assert summary["sec_per_step_recent"] == pytest.approx(1.5)

    # Exact PAUSE_GAP_CAP_SEC boundary counts as a rate.
    pts_boundary = [
        LossPoint(step=0, loss=0.5, wall_time=0.0),
        LossPoint(step=900, loss=0.4, wall_time=PAUSE_GAP_CAP_SEC),
    ]
    s_boundary = summarize_loss_series(LossSeries("csv", tuple(pts_boundary), ("loss",)))
    assert s_boundary["elapsed_sec"] == pytest.approx(1800.0)
    assert s_boundary["sec_per_step_median"] == pytest.approx(2.0)
    assert s_boundary["sec_per_step_recent"] == pytest.approx(2.0)

    # 2. All-pause gaps produce clamped elapsed_sec without sec_per_step_* keys.
    pts_all_pause = [
        LossPoint(step=1, loss=0.5, wall_time=0.0),
        LossPoint(step=2, loss=0.4, wall_time=5000.0),
    ]
    s_all_pause = summarize_loss_series(LossSeries("csv", tuple(pts_all_pause), ("loss",)))
    assert s_all_pause["elapsed_sec"] == pytest.approx(PAUSE_GAP_CAP_SEC)
    assert "sec_per_step_median" not in s_all_pause
    assert "sec_per_step_recent" not in s_all_pause

    # 3. sec_per_step_recent uses time / steps over the last 50 non-pause intervals;
    #    sec_per_step_median uses time / steps over all non-pause intervals.
    pts_drift: list[LossPoint] = [LossPoint(step=0, loss=0.5, wall_time=0.0)]
    t = 0.0
    for step in range(1, 101):
        t += 1.0  # first 100 steps at 1.0 s/step
        pts_drift.append(LossPoint(step=step, loss=0.5 - step * 0.001, wall_time=t))
    for step in range(101, 151):
        t += 4.0  # last 50 steps at 4.0 s/step
        pts_drift.append(LossPoint(step=step, loss=0.4 - (step - 100) * 0.001, wall_time=t))
    s_drift = summarize_loss_series(LossSeries("csv", tuple(pts_drift), ("loss",)))
    assert s_drift["sec_per_step_median"] == pytest.approx(2.0)
    assert s_drift["sec_per_step_recent"] == pytest.approx(4.0)
    assert s_drift["elapsed_sec"] == pytest.approx(100.0 + 200.0)


@pytest.mark.parametrize("true_sps", [0.4, 0.6, 1.4, 1.6])
def test_whole_second_timestamps_pace_accuracy(true_sps: float):
    """Finding 8: integer whole-second and ISO-8601 timestamps yield accurate pace."""
    lines = ["step,loss,time"]
    for step in range(1, 1001):
        ts = int(1_760_000_000.3 + step * true_sps)
        lines.append(f"{step},0.5,{ts}")
    summary = summarize_loss_series(parse_loss_csv("\n".join(lines)))
    assert summary["sec_per_step_median"] == pytest.approx(true_sps, abs=0.02)
    assert summary["sec_per_step_recent"] == pytest.approx(true_sps, abs=0.05)

    iso_lines = ["step,loss,time"]
    for step in range(1, 201):
        ts = int(1_760_000_000.3 + step * true_sps)
        iso = datetime.fromtimestamp(ts, timezone.utc).strftime("%Y-%m-%d %H:%M:%S")
        iso_lines.append(f"{step},0.5,{iso}")
    iso_summary = summarize_loss_series(parse_loss_csv("\n".join(iso_lines)))
    assert iso_summary["sec_per_step_median"] == pytest.approx(true_sps, abs=0.02)
    assert iso_summary["sec_per_step_recent"] == pytest.approx(true_sps, abs=0.05)


def test_sparse_logging_intervals_over_1800s_and_real_pause_detection(tmp_path: Path):
    """Finding 9: sparse logs (log_every=100 at 20-40 s/it) are not clamped as pauses,
    while a genuine >3x overnight gap inside a sparse run IS clamped and excluded."""
    # 1. CSV: 1 row per 100 steps at 40 s/it -> dt=4000s per interval, not a pause.
    csv_lines = ["step,loss,time"]
    for i in range(1, 11):
        s = i * 100
        csv_lines.append(f"{s},0.5,{1_760_000_000.0 + s * 40.0:.1f}")
    s_sparse = summarize_loss_series(parse_loss_csv("\n".join(csv_lines)))
    assert s_sparse["elapsed_sec"] == pytest.approx(36_000.0)
    assert s_sparse["sec_per_step_median"] == pytest.approx(40.0)
    assert s_sparse["sec_per_step_recent"] == pytest.approx(40.0)

    # 2. AI-Toolkit loss_log.db with log_every=100 at 20 s/it -> dt=2000s per interval.
    db_path = tmp_path / "sparse_aitk.db"
    step_rows = [(i * 100, 1_760_000_000.0 + i * 100 * 20.0) for i in range(1, 11)]
    metric_rows = [(i * 100, "loss/loss", 0.5) for i in range(1, 11)]
    _create_db(db_path, metric_rows=metric_rows, step_rows=step_rows)
    s_aitk = summarize_loss_series(parse_aitoolkit_loss_db(db_path))
    assert s_aitk["elapsed_sec"] == pytest.approx(18_000.0)
    assert s_aitk["sec_per_step_median"] == pytest.approx(20.0)
    assert s_aitk["sec_per_step_recent"] == pytest.approx(20.0)

    # 3. Sparse log at 20 s/it WITH a 5-hour overnight pause (200 s/it > 3x 20 s/it).
    pts_sparse_pause = [
        LossPoint(step=100, loss=0.5, wall_time=0.0),
        LossPoint(step=200, loss=0.45, wall_time=2000.0),   # 20 s/it
        LossPoint(step=300, loss=0.40, wall_time=4000.0),   # 20 s/it
        LossPoint(step=400, loss=0.35, wall_time=24_000.0),  # 20,000s gap (200 s/it) -> pause!
        LossPoint(step=500, loss=0.30, wall_time=26_000.0),  # 20 s/it
    ]
    s_sp = summarize_loss_series(LossSeries("csv", tuple(pts_sparse_pause), ("loss",)))
    assert s_sp["elapsed_sec"] == pytest.approx(2000.0 + 2000.0 + PAUSE_GAP_CAP_SEC + 2000.0)
    assert s_sp["sec_per_step_median"] == pytest.approx(20.0)
    assert s_sp["sec_per_step_recent"] == pytest.approx(20.0)


def test_started_at_and_last_step_at_unix_utc_bounds_and_no_wall_time_defaults():
    # No wall_time: first_step & last_step still emitted, no timing keys.
    pts_no_wt = [LossPoint(step=100, loss=0.5), LossPoint(step=500, loss=0.2)]
    s_no_wt = summarize_loss_series(LossSeries("csv", tuple(pts_no_wt), ("loss",)))
    assert s_no_wt["first_step"] == 100
    assert s_no_wt["last_step"] == 500
    assert s_no_wt["total_steps"] == 2
    for key in (
        "elapsed_sec",
        "sec_per_step_median",
        "sec_per_step_recent",
        "started_at_unix",
        "last_step_at_unix",
    ):
        assert key not in s_no_wt
    curve_no_wt = downsample_loss_curve(pts_no_wt)
    assert all("elapsed_sec" not in p for p in curve_no_wt)

    # Relative elapsed (0, 10): elapsed/pace emitted, unix timestamps NOT emitted.
    pts_rel = [
        LossPoint(step=1, loss=0.5, wall_time=0.0),
        LossPoint(step=11, loss=0.4, wall_time=20.0),
    ]
    s_rel = summarize_loss_series(LossSeries("csv", tuple(pts_rel), ("loss",)))
    assert s_rel["elapsed_sec"] == pytest.approx(20.0)
    assert "started_at_unix" not in s_rel
    assert "last_step_at_unix" not in s_rel

    # Exact [2000-01-01, 2100-01-01] inclusive boundaries emitted; outside rejected.
    lo_ok = 946684800.0
    hi_ok = 4102444800.0
    s_ok = summarize_loss_series(
        LossSeries(
            "csv",
            (
                LossPoint(step=1, loss=0.5, wall_time=lo_ok),
                LossPoint(step=2, loss=0.4, wall_time=hi_ok),
            ),
            ("loss",),
        )
    )
    assert s_ok["started_at_unix"] == pytest.approx(lo_ok)
    assert s_ok["last_step_at_unix"] == pytest.approx(hi_ok)

    s_out = summarize_loss_series(
        LossSeries(
            "csv",
            (
                LossPoint(step=1, loss=0.5, wall_time=lo_ok - 1.0),
                LossPoint(step=2, loss=0.4, wall_time=hi_ok + 1.0),
            ),
            ("loss",),
        )
    )
    assert "started_at_unix" not in s_out
    assert "last_step_at_unix" not in s_out

    # Empty series stays well-formed without crashing.
    s_empty = summarize_loss_series(LossSeries("csv", (), ("loss",)))
    assert s_empty["total_steps"] == 0
    assert "first_step" not in s_empty
    assert "elapsed_sec" not in s_empty


# ── T2-2: Uniform bucket loss_std & drop global-min pinning ──────────────────


def test_downsample_uniform_buckets_population_loss_std_and_no_min_pin():
    # Direct _bucket_average check: population std divides by n, omitted for n==1.
    singleton = _bucket_average([LossPoint(step=5, loss=0.5)])
    assert "loss_std" not in singleton

    pair = _bucket_average([LossPoint(step=1, loss=1.0), LossPoint(step=2, loss=3.0)])
    assert pair["loss"] == pytest.approx(2.0)
    assert pair["loss_std"] == pytest.approx(1.0)

    quad = _bucket_average(
        [
            LossPoint(step=1, loss=2.0),
            LossPoint(step=2, loss=4.0),
            LossPoint(step=3, loss=4.0),
            LossPoint(step=4, loss=6.0),
        ]
    )
    expected_std = math.sqrt(((2 - 4) ** 2 + 0 + 0 + (6 - 4) ** 2) / 4)
    assert quad["loss_std"] == pytest.approx(expected_std)

    # Full downsampling: uniform buckets over ordered[1:-1], exact endpoints, no raw min pin.
    pts = [
        LossPoint(step=i, loss=(0.001 if i == 42 else 1.0), wall_time=float(i * 2))
        for i in range(1, 101)
    ]
    curve = downsample_loss_curve(pts, max_points=12)
    assert len(curve) == 12
    assert curve[0]["step"] == 1
    assert curve[-1]["step"] == 100
    assert "loss_std" not in curve[0]
    assert "loss_std" not in curve[-1]
    assert curve[0]["elapsed_sec"] == pytest.approx(0.0)
    assert curve[-1]["elapsed_sec"] == pytest.approx(198.0)
    # Raw step 42 at 0.001 must NOT be pinned; its bucket average is > 0.5 with loss_std > 0.
    assert not any(p["loss"] == pytest.approx(0.001) for p in curve)
    spike_buckets = [p for p in curve[1:-1] if p["loss_std"] > 0]
    assert len(spike_buckets) == 1
    assert spike_buckets[0]["loss"] > 0.8

    # summarize_loss_series still reports exact min_loss and min_loss_step.
    summary = summarize_loss_series(LossSeries("csv", tuple(pts), ("loss",)))
    assert summary["min_loss"] == pytest.approx(0.001)
    assert summary["min_loss_step"] == 42

    # When n <= max_points (no bucketing), no point gets loss_std.
    unbucketed = downsample_loss_curve(pts[:10], max_points=10)
    assert len(unbucketed) == 10
    assert all("loss_std" not in p for p in unbucketed)


def test_reserved_curve_keys_protect_loss_std_and_elapsed_sec():
    assert "loss_std" in _RESERVED_CURVE_KEYS
    assert "elapsed_sec" in _RESERVED_CURVE_KEYS

    hostile = LossPoint(
        step=10,
        loss=0.5,
        extras={"loss_std": 99.0, "loss/std": 88.0, "elapsed_sec": 77.0, "val_loss": 0.4},
    )
    pt_dict = _point_to_curve_dict(hostile, elapsed_sec=12.0)
    assert pt_dict["elapsed_sec"] == pytest.approx(12.0)
    assert "loss_std" not in pt_dict
    assert pt_dict["val_loss"] == pytest.approx(0.4)

    bucket_dict = _bucket_average(
        [hostile, LossPoint(step=11, loss=0.5, extras={"loss_std": 55.0})],
        elapsed_by_step={10: 12.0, 11: 14.0},
    )
    assert bucket_dict["loss_std"] == pytest.approx(0.0)
    assert bucket_dict["elapsed_sec"] == pytest.approx(13.0)


# ── T2-3: Widened extra metrics, deterministic 16-key cap, & alias ───────────


def test_extra_metric_tier_patterns_and_exclusions():
    allowed = {
        "val_loss": 0,
        "val/loss": 0,
        "loss/normal": 1,
        "loss_recon": 1,
        "ema_loss": 1,
        "ema_loss_099": 1,
        "grad_norm": 2,
        "grad_norm_unet": 2,
        "grad/norm": 2,
        "grad_clip": 2,
        "timestep/0": 3,
        "t_bucket_500": 3,
    }
    for key, expected_tier in allowed.items():
        assert _extra_metric_tier(key, "loss/loss") == expected_tier, f"wrong tier for {key}"

    rejected = [
        "loss/loss",
        "loss",
        "lr",
        "learning_rate",
        "epoch",
        "step",
        "global_step",
        "wall_time",
        "timestamp",
        "time",
        "elapsed_sec",
        "elapsed",
        "loss_std",
        "loss/std",
        "gpu_mem_mb",
        "clip_nn_max",
        "laion_aesthetic_mean",
    ]
    for key in rejected:
        assert _extra_metric_tier(key, "loss/loss") is None, f"expected rejected: {key}"


def test_extra_metric_cap_priority_tiers_and_truncation_warning_csv_and_db(tmp_path: Path):
    assert MAX_EXTRA_METRIC_KEYS == 16

    # Build 20 distinct canonical keys across all 4 tiers (+ val/loss sharing slot with val_loss):
    # Tier 0 (1 canonical slot): val_loss + val/loss
    # Tier 1 (8): ema_loss, loss_a..loss_g
    # Tier 2 (7): grad_a..grad_g
    # Tier 3 (4): t_bucket_0..t_bucket_3
    # Cap 16 should keep: Tier 0 (1) + Tier 1 (8) + Tier 2 (7) = 16; drop all 4 Tier 3 keys.
    extra_cols = [
        "t_bucket_3",
        "t_bucket_2",
        "t_bucket_1",
        "t_bucket_0",
        "grad_g",
        "grad_f",
        "grad_e",
        "grad_d",
        "grad_c",
        "grad_b",
        "grad_a",
        "loss_g",
        "loss_f",
        "loss_e",
        "loss_d",
        "loss_c",
        "loss_b",
        "loss_a",
        "ema_loss",
        "val/loss",
        "val_loss",
        "loss_std",  # reserved -> ignored, does not consume a slot
    ]
    header = ",".join(["step", "loss", *extra_cols])
    values = ",".join(["10", "0.5", *[f"{0.1 + i * 0.01:.2f}" for i in range(len(extra_cols))]])
    series_csv = parse_loss_csv(f"{header}\n{values}\n")

    assert len(series_csv.points) == 1
    extras = series_csv.points[0].extras
    assert extras is not None
    assert len(extras) == 16
    assert "val_loss" in extras
    assert "ema_loss" in extras
    assert all(f"loss_{ch}" in extras for ch in "abcdefg")
    assert all(f"grad_{ch}" in extras for ch in "abcdefg")
    assert all(f"t_bucket_{i}" not in extras for i in range(4))
    assert "loss_std" not in extras
    assert any("Truncated 4 extra metric key(s)" in w for w in series_csv.warnings)

    # Same deterministic tier cap in parse_aitoolkit_loss_db.
    db_path = tmp_path / "capped.db"
    db_metrics: list[tuple[int, str, float | None]] = [(10, "loss/loss", 0.5)]
    for idx, col in enumerate(extra_cols):
        db_metrics.append((10, col, 0.1 + idx * 0.01))
    _create_db(db_path, metric_rows=db_metrics, step_rows=[(10, 100.0)])

    series_db = parse_aitoolkit_loss_db(db_path)
    assert series_db is not None
    assert series_db.points[0].extras is not None
    assert set(series_db.points[0].extras.keys()) == set(extras.keys())
    assert any("Truncated 4 extra metric key(s)" in w for w in series_db.warnings)


def test_widened_metrics_flow_through_curve_and_checkpoint_stats():
    csv_text = (
        "step,loss,ema_loss,grad/unet,timestep/0,t_bucket_500\n"
        "10,0.40,0.42,1.20,0.35,0.45\n"
        "20,0.30,0.36,0.80,0.25,0.35\n"
    )
    series = parse_loss_csv(csv_text)
    curve = downsample_loss_curve(series.points)
    assert curve[0]["ema_loss"] == pytest.approx(0.42)
    assert curve[0]["grad_unet"] == pytest.approx(1.20)
    assert curve[0]["timestep_0"] == pytest.approx(0.35)
    assert curve[0]["t_bucket_500"] == pytest.approx(0.45)

    loss_mean, _, metrics = checkpoint_loss_stats(series, step=20)
    assert loss_mean == pytest.approx(0.35)
    assert metrics == {
        "ema_loss": pytest.approx(0.39),
        "grad/unet": pytest.approx(1.00),
        "t_bucket_500": pytest.approx(0.40),
        "timestep/0": pytest.approx(0.30),
    }


def test_blank_primary_csv_edge_cases_multiple_rows_malformed_and_nan():
    csv_text = (
        "step,loss,val_loss,grad_norm\n"
        "10,0.50,,1.0\n"
        # Two blank-primary rows for the same unmatched step 20 -> 2 rows had no primary loss.
        "20,,0.41,\n"
        "20,,,0.95\n"
        # Malformed non-numeric primary row -> counted as malformed, not no-primary.
        "30,oops,0.30,\n"
        # Non-finite primary + blank-primary for step 40 -> NaN warning, not double-counted.
        "40,,0.25,\n"
        "40,NaN,,\n"
    )
    series = parse_loss_csv(csv_text)
    assert [p.step for p in series.points] == [10]
    assert any("2 row(s) had no primary loss" in w for w in series.warnings)
    assert any("Skipped 1 malformed or non-numeric CSV row(s)" in w for w in series.warnings)
    assert any("Loss became NaN/non-finite at step 40 (1 step(s) skipped)" in w for w in series.warnings)


def test_resumed_csv_clears_prior_extras_but_keeps_blank_primary_merges():
    """Finding 14: a second primary row for a resumed step clears stale extras from the
    first row, while blank-primary extra rows still merge in either order."""
    csv_resumed = (
        "step,loss,val_loss\n"
        "500,0.90,0.95\n"
        "600,0.80,\n"
        "500,0.20,\n"
        "600,0.18,\n"
        "700,,0.42\n"
        "700,0.15,\n"
        "800,0.12,\n"
        "800,,0.33\n"
        "900,0.70,0.75\n"
        "900,0.11,\n"
        "900,,0.22\n"
    )
    series = parse_loss_csv(csv_resumed)
    by_step = {p.step: p for p in series.points}
    assert by_step[500].loss == pytest.approx(0.20)
    assert by_step[500].extras is None
    assert by_step[600].loss == pytest.approx(0.18)
    assert by_step[600].extras is None
    assert by_step[700].loss == pytest.approx(0.15)
    assert by_step[700].extras == {"val_loss": pytest.approx(0.42)}
    assert by_step[800].loss == pytest.approx(0.12)
    assert by_step[800].extras == {"val_loss": pytest.approx(0.33)}
    assert by_step[900].loss == pytest.approx(0.11)
    assert by_step[900].extras == {"val_loss": pytest.approx(0.22)}
