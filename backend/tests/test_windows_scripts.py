"""Structural guards for Windows PowerShell & batch launcher scripts.

Windows PowerShell 5.1 reads UTF-8 `.ps1` files without a BOM as Windows-1252,
so non-ASCII punctuation (em dashes, curly quotes, ellipses) silently corrupts
string literals (docs/dev/environment-setup.md). This test runs on every
platform (including Linux CI) to block non-ASCII bytes before merge, and on
Windows also runs PowerShell's AST parser over both `.ps1` files.
"""
from __future__ import annotations

import re
import socket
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


def _extract_launcher_csharp() -> str:
    text = (ROOT / "scripts" / "launcher.ps1").read_text(encoding="ascii")
    m = re.search(r'Add-Type\s+-TypeDefinition\s+@"\r?\n(.*?)\r?\n"@', text, re.S)
    assert m is not None, "Could not locate C# Add-Type block in scripts/launcher.ps1"
    return m.group(1)


def test_launcher_has_no_powershell_task_run_delegates() -> None:
    """PowerShell 5.1 scriptblocks cast to [Action] inside Task::Run fail silently
    on ThreadPool threads ('There is no Runspace available to run scripts in this
    thread'). Background work must live inside the C# CrucibleLauncher types."""
    text = (ROOT / "scripts" / "launcher.ps1").read_text(encoding="ascii")
    # Strip the embedded C# Add-Type block so we only scan PowerShell code.
    ps_only = re.sub(r'Add-Type\s+-TypeDefinition\s+@"\r?\n.*?\r?\n"@', "", text, flags=re.S)
    assert "Task]::Run" not in ps_only, (
        "scripts/launcher.ps1 calls [Task]::Run from PowerShell; move background work "
        "into C# CrucibleLauncher so PowerShell 5.1 ThreadPool threads never throw."
    )


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@pytest.mark.skipif(sys.platform != "win32", reason="Windows C# ProcessRunner stop/restart test")
def test_launcher_process_runner_stop_and_restart(tmp_path: Path) -> None:
    cs_file = tmp_path / "runner.cs"
    cs_file.write_text(_extract_launcher_csharp(), encoding="ascii")

    # Fake backend replicating backend/main.py's Windows shutdown/restart behavior:
    # touches sentinel and terminates itself immediately via os.kill(pid, SIGTERM),
    # which drops the TCP socket before the HTTP 204 flushes on Windows.
    fake_server = tmp_path / "fake_server.py"
    fake_server.write_text(
        "import os, signal, sys, threading\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "from pathlib import Path\n"
        "port = int(sys.argv[1])\n"
        "root = Path(sys.argv[2])\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_POST(self):\n"
        "        if self.path == '/api/v1/shutdown':\n"
        "            (root / '.shutdown').write_text('1')\n"
        "            os.kill(os.getpid(), signal.SIGTERM)\n"
        "        elif self.path == '/api/v1/restart':\n"
        "            (root / '.restart').write_text('1')\n"
        "            os.kill(os.getpid(), signal.SIGTERM)\n"
        "        else:\n"
        "            self.send_response(404); self.end_headers()\n"
        "    def log_message(self, *a): pass\n"
        "srv = HTTPServer(('127.0.0.1', port), H)\n"
        "print('READY', flush=True)\n"
        "srv.serve_forever()\n",
        encoding="utf-8",
    )

    # Wrapper replicating manage.ps1's restart loop + .shutdown clean-exit check.
    wrapper = tmp_path / "wrapper.ps1"
    wrapper.write_text(
        "param([string]$Py, [string]$Server, [int]$Port, [string]$Root)\n"
        "while ($true) {\n"
        "    & $Py $Server $Port $Root\n"
        "    if (Test-Path \"$Root\\.restart\") {\n"
        "        Remove-Item \"$Root\\.restart\" -Force\n"
        "        Write-Output 'RESTARTED'\n"
        "    } else {\n"
        "        break\n"
        "    }\n"
        "}\n"
        "if (Test-Path \"$Root\\.shutdown\") {\n"
        "    Remove-Item \"$Root\\.shutdown\" -Force\n"
        "    exit 0\n"
        "}\n"
        "exit 1\n",
        encoding="ascii",
    )

    port_live = _pick_free_port()
    port_dead = _pick_free_port()

    driver = tmp_path / "driver.ps1"
    driver.write_text(
        f"$cs = Get-Content -LiteralPath '{cs_file}' -Raw\n"
        "Add-Type -TypeDefinition $cs\n"
        "$r = New-Object CrucibleLauncher.ProcessRunner\n"
        "\n"
        "# 1. Start fake server under wrapper, trigger RequestRestartAsync, then StopServerAsync\n"
        f"$wArgs = \"-NoProfile -ExecutionPolicy Bypass -File `\"{wrapper}`\" `\"{sys.executable}`\" `\"{fake_server}`\" {port_live} `\"{tmp_path}`\"\"\n"
        f"$r.Start('powershell.exe', $wArgs, '{tmp_path}', $null)\n"
        "$lines = New-Object System.Collections.Generic.List[string]\n"
        "$deadline = (Get-Date).AddSeconds(10)\n"
        "$readyCount = 0\n"
        "while ($readyCount -lt 1 -and (Get-Date) -lt $deadline) {\n"
        "    $l = $null\n"
        "    while ($r.Lines.TryDequeue([ref]$l)) { $lines.Add($l); if ($l -eq 'READY') { $readyCount++ } }\n"
        "    Start-Sleep -Milliseconds 50\n"
        "}\n"
        "if ($readyCount -lt 1) { $r.KillTree(); throw 'Server did not become READY' }\n"
        "\n"
        f"$r.RequestRestartAsync('http://127.0.0.1:{port_live}/api/v1/restart', 3000)\n"
        "$deadline = (Get-Date).AddSeconds(10)\n"
        "while ($readyCount -lt 2 -and (Get-Date) -lt $deadline) {\n"
        "    $l = $null\n"
        "    while ($r.Lines.TryDequeue([ref]$l)) { $lines.Add($l); if ($l -eq 'READY') { $readyCount++ } }\n"
        "    Start-Sleep -Milliseconds 50\n"
        "}\n"
        "if ($readyCount -lt 2) { $r.KillTree(); throw \"Restart did not respawn server. Lines: $($lines -join '; ')\" }\n"
        "if (($lines | Where-Object { $_ -match 'Restart request failed' }).Count -gt 0) {\n"
        "    $r.KillTree(); throw \"False restart failure logged: $($lines -join '; ')\"\n"
        "}\n"
        "\n"
        "$t0 = Get-Date\n"
        f"$r.StopServerAsync('http://127.0.0.1:{port_live}/api/v1/shutdown', 3000, 15000)\n"
        "$deadline = (Get-Date).AddSeconds(6)\n"
        "while ($r.IsRunning -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 50 }\n"
        "$stopMs = ((Get-Date) - $t0).TotalMilliseconds\n"
        "if ($r.IsRunning) { $r.KillTree(); throw 'StopServerAsync did not stop running server' }\n"
        "if ($r.ExitCode -ne 0) { throw \"Expected clean ExitCode 0, got $($r.ExitCode)\" }\n"
        "\n"
        "# 2. StopServerAsync falls back to KillTree when nothing listens on the port\n"
        f"$r.Start('{sys.executable}', '-c \"import time; time.sleep(60)\"', '{tmp_path}', $null)\n"
        "Start-Sleep -Milliseconds 200\n"
        f"$r.StopServerAsync('http://127.0.0.1:{port_dead}/api/v1/shutdown', 1500, 5000)\n"
        "$deadline = (Get-Date).AddSeconds(6)\n"
        "while ($r.IsRunning -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 50 }\n"
        "if ($r.IsRunning) { $r.KillTree(); throw 'StopServerAsync fallback did not kill non-HTTP child' }\n"
        "\n"
        "# 3. RequestRestartAsync logs failure when port is unreachable\n"
        "$l = $null; while ($r.Lines.TryDequeue([ref]$l)) { }\n"
        f"$r.RequestRestartAsync('http://127.0.0.1:{port_dead}/api/v1/restart', 1500)\n"
        "$gotFail = $false\n"
        "$deadline = (Get-Date).AddSeconds(5)\n"
        "while (-not $gotFail -and (Get-Date) -lt $deadline) {\n"
        "    $l = $null\n"
        "    while ($r.Lines.TryDequeue([ref]$l)) { if ($l -match 'Restart request failed') { $gotFail = $true } }\n"
        "    Start-Sleep -Milliseconds 50\n"
        "}\n"
        "if (-not $gotFail) { throw 'Expected Restart request failed on closed port' }\n"
        "Write-Output \"RUNNER_TEST_OK stop_ms=$([int]$stopMs)\"\n",
        encoding="ascii",
    )

    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(driver)],
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert res.returncode == 0, f"ProcessRunner test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "RUNNER_TEST_OK" in res.stdout
    assert not (tmp_path / ".shutdown").exists()
    assert not (tmp_path / ".restart").exists()
