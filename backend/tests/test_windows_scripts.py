"""Structural guards for Windows PowerShell & batch launcher scripts.

Windows PowerShell 5.1 reads UTF-8 `.ps1` files without a BOM as Windows-1252,
so non-ASCII punctuation (em dashes, curly quotes, ellipses) silently corrupts
string literals (docs/dev/environment-setup.md). This test runs on every
platform (including Linux CI) to block non-ASCII bytes before merge, and on
Windows also runs PowerShell's AST parser over both `.ps1` files.
"""
from __future__ import annotations

import subprocess
import sys
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parent.parent.parent
WINDOWS_SCRIPTS = (
    ROOT / "manage.ps1",
    ROOT / "scripts" / "launcher.ps1",
    ROOT / "Crucible.bat",
)


@pytest.mark.parametrize("script_path", WINDOWS_SCRIPTS, ids=lambda p: p.name)
def test_windows_script_is_pure_ascii(script_path: Path) -> None:
    data = script_path.read_bytes()
    # A leading UTF-8 BOM is safe for PowerShell 5.1; enforce pure 7-bit ASCII
    # on the file body so no non-ASCII byte can break Windows-1252 parsing.
    if data.startswith(b"\xef\xbb\xbf"):
        data = data[3:]
    bad = [
        (idx, b)
        for idx, b in enumerate(data)
        if b > 0x7F
    ]
    if bad:
        first_offset = bad[0][0]
        line_no = data[:first_offset].count(b"\n") + 1
        pytest.fail(
            f"{script_path.relative_to(ROOT)} contains {len(bad)} non-ASCII byte(s) "
            f"(first at line {line_no}); Windows PowerShell 5.1 misreads UTF-8 without BOM."
        )


@pytest.mark.skipif(sys.platform != "win32", reason="Windows PowerShell AST parse check")
@pytest.mark.parametrize("ps_file", [ROOT / "manage.ps1", ROOT / "scripts" / "launcher.ps1"], ids=lambda p: p.name)
def test_powershell_scripts_parse_cleanly(ps_file: Path) -> None:
    escaped = str(ps_file).replace("'", "''")
    cmd = (
        "$t=$null; $e=$null; "
        f"[void][System.Management.Automation.Language.Parser]::ParseFile('{escaped}', [ref]$t, [ref]$e); "
        "if ($e.Count) { $e | ForEach-Object { Write-Error ($_.Extent.StartLineNumber.ToString() + ': ' + $_.Message) }; exit 1 }"
    )
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", cmd],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"PowerShell parse error in {ps_file.name}:\n{res.stderr}\n{res.stdout}"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows WPF launcher headless self-test")
def test_launcher_selftest_loads_xaml() -> None:
    res = subprocess.run(
        [
            "powershell.exe",
            "-STA",
            "-NoProfile",
            "-ExecutionPolicy",
            "Bypass",
            "-File",
            str(ROOT / "scripts" / "launcher.ps1"),
            "-SelfTest",
        ],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"launcher.ps1 -SelfTest failed:\n{res.stderr}\n{res.stdout}"
    assert "SELF_TEST_OK" in res.stdout
