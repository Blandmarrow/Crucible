"""Torch-free smoke tests for `backend.scripts.bench_memorization`."""
from __future__ import annotations

import json
import subprocess
import sys
from pathlib import Path

from backend.scripts import bench_memorization


def test_bench_memorization_smoke_streaming_legacy_sqlite(tmp_path: Path, capsys) -> None:
    """Tiny end-to-end run: streaming + legacy + SQLite live scope, JSON schema, and parity."""
    json_out = tmp_path / "bench_report.json"
    rc = bench_memorization.main(
        [
            "--scales",
            "64",
            "--samples",
            "4",
            "--chunk-size",
            "16",
            "--block-size",
            "8",
            "--legacy-max",
            "64",
            "--sqlite",
            "--json",
            str(json_out),
            "--seed",
            "7",
        ]
    )
    assert rc == 0

    stdout = capsys.readouterr().out
    assert "CLIP Memorization Scale Benchmark" in stdout
    assert "streaming" in stdout
    assert "legacy" in stdout
    assert "sqlite_streaming" in stdout
    assert "Parity: PASS" in stdout

    assert json_out.is_file()
    report = json.loads(json_out.read_text(encoding="utf-8"))

    cfg = report["config"]
    assert cfg["scales"] == [64]
    assert cfg["samples"] == 4
    assert cfg["dim"] == 768
    assert cfg["chunk_size"] == 16
    assert cfg["block_size"] == 8
    assert cfg["legacy_max"] == 64
    assert cfg["sqlite"] is True
    assert cfg["keep_db"] is False
    assert cfg["seed"] == 7

    env = report["environment"]
    assert isinstance(env["python"], str) and env["python"]
    assert isinstance(env["numpy"], str) and env["numpy"]

    by_mode = {row["mode"]: row for row in report["results"]}
    assert set(by_mode.keys()) == {"streaming", "legacy", "sqlite_streaming"}

    for mode, row in by_mode.items():
        assert row["scale"] == 64
        assert row["corpus_total"] == 64
        assert row["corpus_embedded"] == 64
        assert row["wall_s"] >= 0.0
        assert row["tracemalloc_peak_mb"] > 0.0
        assert row["rss_peak_mb"] > 0.0
        assert row["rss_delta_mb"] >= 0.0
        assert row["flagged_samples"] >= 1, f"{mode} should flag planted near-duplicates"

    # Exact flagged count must match across all three modes.
    assert (
        by_mode["streaming"]["flagged_samples"]
        == by_mode["legacy"]["flagged_samples"]
        == by_mode["sqlite_streaming"]["flagged_samples"]
    )
    assert by_mode["sqlite_streaming"]["seed_wall_s"] is not None
    assert by_mode["sqlite_streaming"]["db_size_mb"] > 0.0
    assert by_mode["sqlite_streaming"]["db_path"] is None

    parity = report["parity"]
    assert parity["checked"] is True
    assert parity["passed"] is True
    comparisons = {chk["comparison"]: chk for chk in parity["checks"]}
    assert set(comparisons.keys()) == {"streaming_vs_legacy", "sqlite_vs_streaming"}
    for chk in comparisons.values():
        assert chk["passed"] is True
        assert chk["scale"] == 64
        assert chk["max_cosine_diff"] <= 1e-5
        assert chk["max_centroid_diff"] is not None
        assert chk["max_centroid_diff"] <= 1e-5
        assert chk["mismatches"] == []


def test_bench_memorization_skips_legacy_above_legacy_max() -> None:
    """Scales above `--legacy-max` skip legacy baseline and still run streaming cleanly."""
    report = bench_memorization.run_benchmark(
        scales=[32, 64],
        samples=4,
        chunk_size=16,
        block_size=8,
        legacy_max=32,
        sqlite=False,
        seed=11,
    )
    pairs = [(r["scale"], r["mode"]) for r in report["results"]]
    assert pairs == [(32, "streaming"), (32, "legacy"), (64, "streaming")]
    assert report["parity"]["checked"] is True
    assert report["parity"]["passed"] is True
    assert len(report["parity"]["checks"]) == 1
    assert report["parity"]["checks"][0]["scale"] == 32


def test_bench_memorization_keep_db_preserves_and_can_cleanup(tmp_path: Path) -> None:
    """`--keep-db` retains the temp SQLite file and records its path in the report."""
    report = bench_memorization.run_benchmark(
        scales=[16],
        samples=2,
        chunk_size=8,
        block_size=4,
        legacy_max=0,
        sqlite=True,
        keep_db=True,
        seed=3,
    )
    sqlite_rows = [r for r in report["results"] if r["mode"] == "sqlite_streaming"]
    assert len(sqlite_rows) == 1
    db_path = Path(sqlite_rows[0]["db_path"])
    try:
        assert db_path.is_file()
        assert db_path.stat().st_size > 0
    finally:
        # Clean up the temp dir kept by `--keep-db` so tests leave no artifacts behind.
        import shutil

        shutil.rmtree(db_path.parent, ignore_errors=True)


def test_bench_memorization_parity_failure_returns_nonzero(monkeypatch) -> None:
    """CLI exits non-zero when streaming vs legacy parity reports a mismatch."""
    real_check = bench_memorization._check_parity

    def _force_mismatch(*args, **kwargs):
        result = real_check(*args, **kwargs)
        result["passed"] = False
        result["mismatches"] = ["forced test mismatch"]
        return result

    monkeypatch.setattr(bench_memorization, "_check_parity", _force_mismatch)
    rc = bench_memorization.main(
        ["--scales", "16", "--samples", "2", "--chunk-size", "8", "--block-size", "4"]
    )
    assert rc == 1


def test_bench_memorization_import_and_cli_torch_free() -> None:
    """Isolated subprocess proves importing and running the benchmark never imports torch."""
    code = (
        "import sys; "
        "from backend.scripts import bench_memorization as bm; "
        "assert 'torch' not in sys.modules, 'torch imported at import time'; "
        "rc = bm.main(['--scales', '32', '--samples', '4', '--chunk-size', '16', "
        "'--block-size', '8', '--legacy-max', '32', '--sqlite']); "
        "assert rc == 0, f'unexpected rc={rc}'; "
        "assert 'torch' not in sys.modules, 'torch imported at runtime'"
    )
    proc = subprocess.run(
        [sys.executable, "-c", code],
        capture_output=True,
        text=True,
        check=False,
    )
    assert proc.returncode == 0, f"stdout:\n{proc.stdout}\nstderr:\n{proc.stderr}"
