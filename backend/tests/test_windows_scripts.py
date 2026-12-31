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
def test_powershell_scripts_parse_cleanly() -> None:
    files_ps = ", ".join(
        "'" + str(p).replace("'", "''") + "'"
        for p in (ROOT / "manage.ps1", ROOT / "scripts" / "launcher.ps1")
    )
    cmd = (
        f"$failed = $false; foreach ($f in @({files_ps})) {{ "
        "$t=$null; $e=$null; "
        "[void][System.Management.Automation.Language.Parser]::ParseFile($f, [ref]$t, [ref]$e); "
        "if ($e.Count) { $failed = $true; $e | ForEach-Object { Write-Error ($f + ':' + $_.Extent.StartLineNumber.ToString() + ': ' + $_.Message) } } "
        "}; if ($failed) { exit 1 }"
    )
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-Command", cmd],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"PowerShell parse error:\n{res.stderr}\n{res.stdout}"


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


def _strip_csharp_and_comments(ps_text: str) -> str:
    ps_only = re.sub(r'Add-Type\s+-TypeDefinition\s+@"\r?\n.*?\r?\n"@', "", ps_text, flags=re.S)
    return "\n".join(
        line for line in ps_only.splitlines() if not line.lstrip().startswith("#")
    )


@pytest.mark.parametrize("ps_file", [ROOT / "manage.ps1", ROOT / "scripts" / "launcher.ps1"], ids=lambda p: p.name)
def test_powershell_scripts_have_no_bare_if_in_parens(ps_file: Path) -> None:
    """In PowerShell, `(if (...))` in argument position runs `if` as a command name
    and throws CommandNotFoundException at runtime even though Parser::ParseFile passes.
    Always assign to a variable first or use `$(if (...))`."""
    ps_only = _strip_csharp_and_comments(ps_file.read_text(encoding="ascii"))
    hits = [
        (idx + 1, line.strip())
        for idx, line in enumerate(ps_only.splitlines())
        if re.search(r"(?<!\$)\(\s*if\s*\(", line)
    ]
    assert not hits, f"Bare `(if (` found in {ps_file.name}: {hits}"


def test_launcher_port_parsing_avoids_unchecked_int_cast() -> None:
    """Casting `[int]$raw` on 10+ digits throws Int32 overflow inside WPF handlers."""
    ps_only = _strip_csharp_and_comments((ROOT / "scripts" / "launcher.ps1").read_text(encoding="ascii"))
    assert "[int]$raw" not in ps_only
    assert "[int]$pStr" not in ps_only
    assert "[int]::TryParse" in ps_only


@pytest.mark.skipif(sys.platform != "win32", reason="Windows cmd.exe batch behavior test")
def test_crucible_bat_cli_preserves_exit_code(tmp_path: Path) -> None:
    bat_copy = tmp_path / "Crucible.bat"
    bat_copy.write_text((ROOT / "Crucible.bat").read_text(encoding="ascii"), encoding="ascii")
    (tmp_path / "manage.ps1").write_text("exit 7\n", encoding="ascii")

    res = subprocess.run(
        ["cmd.exe", "/c", str(bat_copy), "--cli"],
        input="\r\n",
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 7, f"Expected exit code 7 from --cli, got {res.returncode}\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows C# health probe test")
def test_launcher_health_probe_checks_start_time(tmp_path: Path) -> None:
    cs_file = tmp_path / "runner.cs"
    cs_file.write_text(_extract_launcher_csharp(), encoding="ascii")

    port_live = _pick_free_port()
    port_dead = _pick_free_port()

    fake_health = tmp_path / "fake_health.py"
    fake_health.write_text(
        "import json, sys\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "port = int(sys.argv[1])\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        if self.path == '/api/v1/health':\n"
        "            body = json.dumps({'status': 'ok', 'start_time': 123456.78}).encode()\n"
        "            self.send_response(200)\n"
        "            self.send_header('Content-Type', 'application/json')\n"
        "            self.send_header('Content-Length', str(len(body)))\n"
        "            self.end_headers()\n"
        "            self.wfile.write(body)\n"
        "        else:\n"
        "            self.send_response(404); self.end_headers()\n"
        "    def log_message(self, *a): pass\n"
        "srv = HTTPServer(('127.0.0.1', port), H)\n"
        "print('HEALTH_READY', flush=True)\n"
        "srv.serve_forever()\n",
        encoding="utf-8",
    )

    proc = subprocess.Popen(
        [sys.executable, str(fake_health), str(port_live)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "HEALTH_READY"
        driver = tmp_path / "health_driver.ps1"
        driver.write_text(
            f"$cs = Get-Content -LiteralPath '{cs_file}' -Raw\n"
            "Add-Type -TypeDefinition $cs\n"
            f"$dead = [CrucibleLauncher.ProbeState]::CheckHealthStartTime('http://127.0.0.1:{port_dead}/api/v1/health', 600)\n"
            "if ($null -ne $dead) { throw \"Expected null on dead port, got $dead\" }\n"
            f"$live = [CrucibleLauncher.ProbeState]::CheckHealthStartTime('http://127.0.0.1:{port_live}/api/v1/health', 1000)\n"
            "if ($live -ne '123456.78') { throw \"Expected start_time 123456.78, got $live\" }\n"
            "Write-Output 'HEALTH_PROBE_OK'\n",
            encoding="ascii",
        )
        res = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(driver)],
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res.returncode == 0, f"Health probe test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
        assert "HEALTH_PROBE_OK" in res.stdout
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows portable updater safety tests")
def test_portable_updater_refuses_live_server_and_recovers_rollback(tmp_path: Path) -> None:
    import os
    import shutil

    # Build a minimal portable install tree in tmp_path
    shutil.copy2(ROOT / "manage.ps1", tmp_path / "manage.ps1")
    (tmp_path / "scripts").mkdir()
    shutil.copy2(ROOT / "scripts" / "bind_host.py", tmp_path / "scripts" / "bind_host.py")
    (tmp_path / "python").mkdir()
    # Copy real python stub marker (only Test-Path is needed for Test-IsPortable,
    # and we let bind_host.py fall back or run via sys.executable on PATH).
    (tmp_path / "python" / "python.exe").write_bytes(b"")
    (tmp_path / ".portable").write_text('{"mode":"portable"}', encoding="ascii")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "version.py").write_text('__version__ = "0.0.1"\n', encoding="ascii")

    # Simulate an interrupted swap rollback sitting in .update-staging/rollback
    rb_backend = tmp_path / ".update-staging" / "rollback" / "backend"
    rb_backend.mkdir(parents=True)
    (rb_backend / "version.py").write_text('__version__ = "1.2.3"\n', encoding="ascii")

    # Prepare a local zip with a deliberately mismatched .sha256 so update stops
    # safely right after rollback recovery without needing network access.
    bad_zip = tmp_path / "bad.zip"
    bad_zip.write_bytes(b"not-a-zip")
    (tmp_path / "bad.zip.sha256").write_text("0" * 64 + "  bad.zip\n", encoding="ascii")

    port = _pick_free_port()
    fake_health = tmp_path / "fake_health.py"
    fake_health.write_text(
        "import json, sys\n"
        "from http.server import BaseHTTPRequestHandler, HTTPServer\n"
        "port = int(sys.argv[1])\n"
        "class H(BaseHTTPRequestHandler):\n"
        "    def do_GET(self):\n"
        "        body = json.dumps({'status': 'ok', 'start_time': 1.0}).encode()\n"
        "        self.send_response(200)\n"
        "        self.send_header('Content-Type', 'application/json')\n"
        "        self.send_header('Content-Length', str(len(body)))\n"
        "        self.end_headers()\n"
        "        self.wfile.write(body)\n"
        "    def log_message(self, *a): pass\n"
        "srv = HTTPServer(('127.0.0.1', port), H)\n"
        "print('READY', flush=True)\n"
        "srv.serve_forever()\n",
        encoding="utf-8",
    )

    env = os.environ.copy()
    env["CRUCIBLE_GUI_MODE"] = "1"
    env["CRUCIBLE_PORT"] = str(port)
    env["CRUCIBLE_HOST"] = "127.0.0.1"
    env["CRUCIBLE_UPDATE_ZIP"] = str(bad_zip)
    # Put sys.executable's dir on PATH so bind_host.py can run if needed
    env["PATH"] = str(Path(sys.executable).parent) + os.pathsep + env.get("PATH", "")

    # 1. With a server answering on CRUCIBLE_PORT, update must refuse BEFORE touching staging.
    proc = subprocess.Popen(
        [sys.executable, str(fake_health), str(port)],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert proc.stdout is not None
        assert proc.stdout.readline().strip() == "READY"
        res_live = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "update"],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res_live.returncode != 0
        assert "currently running" in res_live.stdout
        assert (rb_backend / "version.py").exists(), "Refused update must not touch .update-staging"
    finally:
        proc.terminate()
        try:
            proc.wait(timeout=5)
        except subprocess.TimeoutExpired:
            proc.kill()

    # 2. Once stopped, update must restore the leftover rollback before clearing staging.
    res_recover = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "update"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_recover.returncode != 0  # fails on bad.zip SHA-256 mismatch
    assert "restoring backed-up app files" in res_recover.stdout
    assert '1.2.3' in (tmp_path / "backend" / "version.py").read_text(encoding="ascii")


def test_manage_scripts_invoke_pip_as_module() -> None:
    """Hardcoded pip.exe / venv/bin/pip wrappers break when the install folder moves.
    Both scripts must invoke pip via `<venv_python> -m pip` instead."""
    ps_text = _strip_csharp_and_comments((ROOT / "manage.ps1").read_text(encoding="ascii"))
    assert "Scripts\\pip.exe" not in ps_text, "manage.ps1 must call venv\\Scripts\\python.exe -m pip"

    sh_lines = [
        line
        for line in (ROOT / "manage.sh").read_text(encoding="utf-8").splitlines()
        if not line.lstrip().startswith("#")
    ]
    sh_text = "\n".join(sh_lines)
    assert "venv/bin/pip" not in sh_text, "manage.sh must call venv/bin/python -m pip"


@pytest.mark.skipif(sys.platform != "win32", reason="Windows portable start rollback recovery tests")
def test_start_recovers_manifest_rollback_and_cleans_committed_staging(tmp_path: Path) -> None:
    import json
    import os
    import shutil

    shutil.copy2(ROOT / "manage.ps1", tmp_path / "manage.ps1")
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "python.exe").write_bytes(b"")
    (tmp_path / ".portable").write_text('{"mode":"portable"}', encoding="ascii")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "version.py").write_text('__version__ = "9.9.9"\n', encoding="ascii")
    # Simulate a brand-new payload folder added mid-swap that was not in rollback/
    (tmp_path / "extras").mkdir()
    (tmp_path / "extras" / "partial_new.txt").write_text("partial", encoding="ascii")

    staging = tmp_path / ".update-staging"
    rb_backend = staging / "rollback" / "backend"
    rb_backend.mkdir(parents=True)
    (rb_backend / "version.py").write_text('__version__ = "1.4.0"\n', encoding="ascii")
    (staging / "swap-state.json").write_text(
        json.dumps({
            "status": "swapping",
            "phase": "installing",
            "from_version": "1.4.0",
            "to_version": "9.9.9",
            "created_targets": ["extras"],
        }),
        encoding="ascii",
    )
    (staging / "swap.lock").write_text("swapping", encoding="ascii")
    (tmp_path / ".update-in-progress").write_text('{"step":"files"}', encoding="ascii")

    env = os.environ.copy()
    env["CRUCIBLE_GUI_MODE"] = "1"  # exits cleanly when venv is missing, right after rollback check

    # 1. `manage.ps1 start` recovers interrupted swap, removes partial new dir, clears marker
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "start"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode != 0  # venv missing in GUI mode
    assert "restoring backed-up app files" in res.stdout
    assert '1.4.0' in (tmp_path / "backend" / "version.py").read_text(encoding="ascii")
    assert not (tmp_path / "extras").exists(), "Partial new target should be removed during rollback"
    assert not staging.exists()
    assert not (tmp_path / ".update-in-progress").exists()

    # 2. Phase-1a/1b crash (phase="backing_up"): untouched live dirs (e.g. frontend/dist)
    #    and live self-scripts (e.g. scripts/launcher.ps1 when rollback/scripts is partial)
    #    MUST survive recovery intact.
    (tmp_path / "frontend" / "dist").mkdir(parents=True)
    (tmp_path / "frontend" / "dist" / "index.html").write_text("<html>ok</html>", encoding="ascii")
    (tmp_path / "scripts").mkdir(exist_ok=True)
    (tmp_path / "scripts" / "launcher.ps1").write_text("# intact live launcher\n", encoding="ascii")
    (tmp_path / "scripts" / "bind_host.py").write_text("# intact bind_host\n", encoding="ascii")
    rb_scripts = staging / "rollback" / "scripts"
    rb_scripts.mkdir(parents=True)
    # Only 1 of 2 files made it into rollback/scripts before power loss
    (rb_scripts / "bind_host.py").write_text("# partial backup\n", encoding="ascii")
    rb_backend.mkdir(parents=True)
    (rb_backend / "version.py").write_text('__version__ = "1.4.0"\n', encoding="ascii")
    shutil.rmtree(tmp_path / "backend")
    (staging / "swap-state.json").write_text(
        json.dumps({
            "status": "swapping",
            "phase": "backing_up",
            "from_version": "1.4.0",
            "to_version": "9.9.9",
            "created_targets": [],
        }),
        encoding="ascii",
    )
    res_p1 = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "start"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res_p1.returncode != 0
    assert '1.4.0' in (tmp_path / "backend" / "version.py").read_text(encoding="ascii")
    assert (tmp_path / "frontend" / "dist" / "index.html").is_file(), "Untouched live target was wiped during Phase-1 recovery"
    assert (tmp_path / "scripts" / "launcher.ps1").is_file(), "Live scripts/launcher.ps1 was pruned from a partial Phase-1b rollback"
    assert not staging.exists()

    # 3. `status: "committed"` cleans up staging without reverting the new version
    rb_backend.mkdir(parents=True)
    (rb_backend / "version.py").write_text('__version__ = "1.0.0"\n', encoding="ascii")
    (tmp_path / "backend" / "version.py").write_text('__version__ = "2.0.0"\n', encoding="ascii")
    (staging / "swap-state.json").write_text(
        json.dumps({"status": "committed", "phase": "committed", "from_version": "1.0.0", "to_version": "2.0.0"}),
        encoding="ascii",
    )
    res2 = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "start"],
        cwd=str(tmp_path),
        env=env,
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res2.returncode != 0  # venv missing in GUI mode
    assert '2.0.0' in (tmp_path / "backend" / "version.py").read_text(encoding="ascii")
    assert not staging.exists()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows portable live-update lock liveness tests")
def test_recovery_refuses_while_updater_pid_is_alive_and_recovers_after_exit(tmp_path: Path) -> None:
    import json
    import os
    import shutil

    shutil.copy2(ROOT / "manage.ps1", tmp_path / "manage.ps1")
    (tmp_path / "python").mkdir()
    (tmp_path / "python" / "python.exe").write_bytes(b"")
    (tmp_path / ".portable").write_text('{"mode":"portable"}', encoding="ascii")
    (tmp_path / "backend").mkdir()
    (tmp_path / "backend" / "version.py").write_text('__version__ = "2.0.0"\n', encoding="ascii")
    (tmp_path / "scripts" / "pad2" / "nested").mkdir(parents=True)
    (tmp_path / "scripts" / "pad2" / "nested" / "stray.txt").write_text("stray", encoding="ascii")
    (tmp_path / "scripts" / "keep.ps1").write_text("# new\n", encoding="ascii")

    staging = tmp_path / ".update-staging"
    rb_backend = staging / "rollback" / "backend"
    rb_backend.mkdir(parents=True)
    (rb_backend / "version.py").write_text('__version__ = "1.7.1"\n', encoding="ascii")
    rb_scripts = staging / "rollback" / "scripts"
    rb_scripts.mkdir(parents=True)
    (rb_scripts / "keep.ps1").write_text("# old\n", encoding="ascii")
    (staging / "swap-state.json").write_text(
        json.dumps({
            "status": "swapping",
            "phase": "installing",
            "from_version": "1.7.1",
            "to_version": "2.0.0",
            "created_targets": [],
        }),
        encoding="ascii",
    )

    # Spawn a live dummy process representing an active updater and record its PID + StartTime.
    sleeper = subprocess.Popen(
        [sys.executable, "-c", "import time; print('UP', flush=True); time.sleep(60)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert sleeper.stdout is not None
        assert sleeper.stdout.readline().strip() == "UP"
        ft_res = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                f"(Get-Process -Id {sleeper.pid}).StartTime.ToFileTimeUtc()",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert ft_res.returncode == 0, ft_res.stderr
        start_ft = ft_res.stdout.strip()
        (staging / "swap.lock").write_text(
            json.dumps({"pid": sleeper.pid, "start_time_utc": start_ft}),
            encoding="ascii",
        )

        env = os.environ.copy()
        env["CRUCIBLE_GUI_MODE"] = "1"

        # 1. While the lock owner is alive, start must refuse and leave staging & files untouched.
        res_live = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "start"],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res_live.returncode != 0
        assert "update is currently in progress" in res_live.stdout
        assert '2.0.0' in (tmp_path / "backend" / "version.py").read_text(encoding="ascii")
        assert staging.is_dir()

        # 2. If start_time_utc does NOT match the live PID (PID reuse), recovery proceeds.
        (staging / "swap.lock").write_text(
            json.dumps({"pid": sleeper.pid, "start_time_utc": "1"}),
            encoding="ascii",
        )
        res_reused = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "start"],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert "restoring backed-up app files" in res_reused.stdout
        assert '1.7.1' in (tmp_path / "backend" / "version.py").read_text(encoding="ascii")
        assert '# old' in (tmp_path / "scripts" / "keep.ps1").read_text(encoding="ascii")
        assert not (tmp_path / "scripts" / "pad2").exists(), "Empty leftover directory should be pruned during recovery"
        assert not staging.exists()
    finally:
        sleeper.terminate()
        try:
            sleeper.wait(timeout=5)
        except subprocess.TimeoutExpired:
            sleeper.kill()

    # 3. Also verify update.lock alone (during download/extract) blocks concurrent start.
    staging.mkdir(parents=True)
    sleeper2 = subprocess.Popen(
        [sys.executable, "-c", "import time; print('UP', flush=True); time.sleep(60)"],
        stdout=subprocess.PIPE,
        stderr=subprocess.PIPE,
        text=True,
    )
    try:
        assert sleeper2.stdout is not None
        assert sleeper2.stdout.readline().strip() == "UP"
        ft_res = subprocess.run(
            [
                "powershell.exe",
                "-NoProfile",
                "-Command",
                f"(Get-Process -Id {sleeper2.pid}).StartTime.ToFileTimeUtc()",
            ],
            capture_output=True,
            text=True,
            timeout=15,
        )
        assert ft_res.returncode == 0, ft_res.stderr
        (staging / "update.lock").write_text(
            json.dumps({"pid": sleeper2.pid, "start_time_utc": ft_res.stdout.strip()}),
            encoding="ascii",
        )
        env = os.environ.copy()
        env["CRUCIBLE_GUI_MODE"] = "1"
        res_dl = subprocess.run(
            ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(tmp_path / "manage.ps1"), "start"],
            cwd=str(tmp_path),
            env=env,
            capture_output=True,
            text=True,
            timeout=30,
        )
        assert res_dl.returncode != 0
        assert "update is currently in progress" in res_dl.stdout
        assert staging.is_dir(), "Concurrent start must not delete .update-staging during download/extract"
    finally:
        sleeper2.terminate()
        try:
            sleeper2.wait(timeout=5)
        except subprocess.TimeoutExpired:
            sleeper2.kill()


@pytest.mark.skipif(sys.platform != "win32", reason="Windows C# ProbeState Git check test")
def test_launcher_git_probe_detects_behind_commits(tmp_path: Path) -> None:
    import os
    import shutil

    if shutil.which("git") is None:
        pytest.skip("git is not installed on PATH")

    cs_file = tmp_path / "probes.cs"
    cs_file.write_text(_extract_launcher_csharp(), encoding="ascii")

    bare = tmp_path / "origin.git"
    clone_uptodate = tmp_path / "clone_uptodate"
    clone_behind = tmp_path / "clone_behind"
    clone_diverged = tmp_path / "clone_diverged"
    clone_ahead = tmp_path / "clone_ahead"
    clone_no_upstream = tmp_path / "clone_no_upstream"
    clone_detached = tmp_path / "clone_detached"
    clone_offline = tmp_path / "clone_offline"
    clone_pusher = tmp_path / "clone_pusher"
    non_git = tmp_path / "non_git"
    non_git.mkdir()

    git_env = os.environ.copy()
    git_env["GIT_CONFIG_GLOBAL"] = os.devnull
    git_env["GIT_CONFIG_NOSYSTEM"] = "1"
    git_env["GIT_TERMINAL_PROMPT"] = "0"
    git_env["GCM_INTERACTIVE"] = "never"

    def _git(args: list[str], cwd: Path) -> None:
        r = subprocess.run(
            ["git", *args],
            cwd=str(cwd),
            env=git_env,
            capture_output=True,
            text=True,
            timeout=20,
        )
        assert r.returncode == 0, f"git {' '.join(args)} failed:\n{r.stdout}\n{r.stderr}"

    def _commit(repo: Path, filename: str, content: str, msg: str) -> None:
        (repo / filename).write_text(content, encoding="utf-8")
        _git(["add", filename], repo)
        _git(
            ["-c", "user.name=Test", "-c", "user.email=test@example.com", "commit", "-m", msg],
            repo,
        )

    # Seed bare origin with initial commit on main
    _git(["init", "--bare", "--initial-branch=main", str(bare)], tmp_path)
    _git(["clone", str(bare), str(clone_pusher)], tmp_path)
    _commit(clone_pusher, "file.txt", "v1\n", "init")
    _git(["push", "-u", "origin", "main"], clone_pusher)

    # Clones taken BEFORE pushing 2 new commits to origin
    _git(["clone", str(bare), str(clone_behind)], tmp_path)
    _git(["clone", str(bare), str(clone_diverged)], tmp_path)
    _commit(clone_diverged, "local_div.txt", "ahead\n", "local diverged")

    # Push 2 new commits to origin
    _commit(clone_pusher, "file.txt", "v2\n", "c2")
    _commit(clone_pusher, "file.txt", "v3\n", "c3")
    _git(["push", "origin", "main"], clone_pusher)

    # Clones taken AFTER pushing 2 new commits to origin
    _git(["clone", str(bare), str(clone_uptodate)], tmp_path)
    _git(["clone", str(bare), str(clone_ahead)], tmp_path)
    _commit(clone_ahead, "local_only.txt", "ahead\n", "local ahead")

    _git(["clone", str(bare), str(clone_no_upstream)], tmp_path)
    _git(["checkout", "-b", "local-only"], clone_no_upstream)

    _git(["clone", str(bare), str(clone_detached)], tmp_path)
    _git(["checkout", "--detach", "HEAD"], clone_detached)

    _git(["clone", str(bare), str(clone_offline)], tmp_path)
    _git(["remote", "set-url", "origin", str(tmp_path / "missing-remote.git")], clone_offline)

    def _psq(p: Path) -> str:
        return str(p).replace("'", "''")

    # Compile C# once and run all probe scenarios in a single PowerShell process.
    driver = tmp_path / "git_probe_driver.ps1"
    driver.write_text(
        f"$cs = Get-Content -LiteralPath '{_psq(cs_file)}' -Raw\n"
        "Add-Type -TypeDefinition $cs\n"
        "$p = New-Object CrucibleLauncher.ProbeState\n"
        "function Wait-GitProbe($probe, [string]$label) {\n"
        "    $dl = (Get-Date).AddSeconds(15)\n"
        "    while (-not $probe.GitDone -and (Get-Date) -lt $dl) { Start-Sleep -Milliseconds 30 }\n"
        "    if (-not $probe.GitDone) { throw \"Git probe timed out ($label)\" }\n"
        "}\n"
        "\n"
        "# 1. Up to date on main\n"
        f"$p.StartGitProbe('{_psq(clone_uptodate)}', $true)\n"
        "Wait-GitProbe $p 'uptodate'\n"
        "if (-not $p.GitChecked) { throw 'Expected GitChecked=true when up to date' }\n"
        "if ($p.GitBehindCount -ne 0) { throw \"Expected 0 behind, got $($p.GitBehindCount)\" }\n"
        "if ($p.GitBranch -ne 'main') { throw \"Expected branch main, got $($p.GitBranch)\" }\n"
        "\n"
        "# 2. Behind by 2 commits after background fetch\n"
        f"$p.StartGitProbe('{_psq(clone_behind)}', $true)\n"
        "Wait-GitProbe $p 'behind'\n"
        "if (-not $p.GitChecked) { throw 'Expected GitChecked=true when behind' }\n"
        "if ($p.GitBehindCount -ne 2) { throw \"Expected 2 behind, got $($p.GitBehindCount)\" }\n"
        "\n"
        "# 3. Diverged branch (1 ahead, 2 behind) counts only behind commits\n"
        f"$p.StartGitProbe('{_psq(clone_diverged)}', $true)\n"
        "Wait-GitProbe $p 'diverged'\n"
        "if (-not $p.GitChecked) { throw 'Expected GitChecked=true when diverged' }\n"
        "if ($p.GitBehindCount -ne 2) { throw \"Expected 2 behind when diverged, got $($p.GitBehindCount)\" }\n"
        "\n"
        "# 4. Ahead of origin only + post-pull local re-check (doFetch=$false) -> 0 behind\n"
        f"$p.StartGitProbe('{_psq(clone_ahead)}', $true)\n"
        "Wait-GitProbe $p 'ahead-fetch'\n"
        "if (-not $p.GitChecked) { throw 'Expected GitChecked=true when ahead' }\n"
        "if ($p.GitBehindCount -ne 0) { throw \"Expected 0 behind when ahead, got $($p.GitBehindCount)\" }\n"
        f"$p.StartGitProbe('{_psq(clone_ahead)}', $false)\n"
        "Wait-GitProbe $p 'ahead-local'\n"
        "if (-not $p.GitChecked) { throw 'Expected GitChecked=true on local re-check' }\n"
        "if ($p.GitBehindCount -ne 0) { throw \"Expected 0 behind on local re-check, got $($p.GitBehindCount)\" }\n"
        "\n"
        "# 5. Unreachable remote (offline): GitChecked=false, does not falsely claim up to date\n"
        f"$p.StartGitProbe('{_psq(clone_offline)}', $true)\n"
        "Wait-GitProbe $p 'offline'\n"
        "if ($p.GitChecked) { throw 'Expected GitChecked=false when fetch fails' }\n"
        "if ($p.GitBehindCount -ne 0) { throw \"Expected 0 behind when offline, got $($p.GitBehindCount)\" }\n"
        "\n"
        "# 6. Branch without upstream fails softly\n"
        f"$p.StartGitProbe('{_psq(clone_no_upstream)}', $true)\n"
        "Wait-GitProbe $p 'no-upstream'\n"
        "if ($p.GitChecked) { throw 'Expected GitChecked=false without upstream' }\n"
        "if ($p.GitBehindCount -ne 0) { throw \"Expected 0 behind without upstream, got $($p.GitBehindCount)\" }\n"
        "\n"
        "# 7. Detached HEAD fails softly\n"
        f"$p.StartGitProbe('{_psq(clone_detached)}', $true)\n"
        "Wait-GitProbe $p 'detached'\n"
        "if ($p.GitChecked) { throw 'Expected GitChecked=false on detached HEAD' }\n"
        "if ($p.GitBehindCount -ne 0) { throw \"Expected 0 behind on detached HEAD, got $($p.GitBehindCount)\" }\n"
        "\n"
        "# 8. Non-git directory fails softly\n"
        f"$p.StartGitProbe('{_psq(non_git)}', $true)\n"
        "Wait-GitProbe $p 'non-git'\n"
        "if ($p.GitChecked) { throw 'Expected GitChecked=false on non-git folder' }\n"
        "if ($p.GitBehindCount -ne 0) { throw \"Expected 0 behind on non-git folder, got $($p.GitBehindCount)\" }\n"
        "\n"
        "# 9. CancelGitProbe suppresses stale completion and allows a clean subsequent probe\n"
        f"$p.StartGitProbe('{_psq(clone_behind)}', $true)\n"
        "$p.CancelGitProbe()\n"
        "Start-Sleep -Milliseconds 150\n"
        "if ($p.GitDone) { throw 'Expected cancelled probe not to set GitDone=true' }\n"
        f"$p.StartGitProbe('{_psq(clone_uptodate)}', $false)\n"
        "Wait-GitProbe $p 'after-cancel'\n"
        "if (-not $p.GitChecked -or $p.GitBehindCount -ne 0) { throw 'Probe after cancel did not publish clean result' }\n"
        "Write-Output 'ALL_GIT_PROBE_CASES_OK'\n",
        encoding="ascii",
    )
    res = subprocess.run(
        ["powershell.exe", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(driver)],
        env=git_env,
        capture_output=True,
        text=True,
        timeout=45,
    )
    assert res.returncode == 0, f"Git probe test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "ALL_GIT_PROBE_CASES_OK" in res.stdout


def test_launcher_ico_asset_exists() -> None:
    ico = ROOT / "docs" / "images" / "icons" / "crucible.ico"
    assert ico.is_file() and ico.stat().st_size > 100


@pytest.mark.skipif(sys.platform != "win32", reason="Windows WPF taskbar shell identity test")
def test_launcher_window_shell_identity(tmp_path: Path) -> None:
    cs_file = tmp_path / "shell_helper.cs"
    cs_file.write_text(_extract_launcher_csharp(), encoding="ascii")

    ico_path = ROOT / "docs" / "images" / "icons" / "crucible.ico"
    expected_app_id = "Blandmarrow.Crucible.Launcher.0123456789abcdef"
    relaunch_cmd = '"powershell.exe" -STA -NoProfile -ExecutionPolicy Bypass -WindowStyle Hidden -File "C:\\Crucible\\scripts\\launcher.ps1"'

    def _psq(s: str) -> str:
        return s.replace("'", "''")

    driver = tmp_path / "shell_driver.ps1"
    driver.write_text(
        "Add-Type -AssemblyName PresentationFramework\n"
        "Add-Type -AssemblyName PresentationCore\n"
        "Add-Type -AssemblyName WindowsBase\n"
        f"$cs = Get-Content -LiteralPath '{_psq(str(cs_file))}' -Raw\n"
        "Add-Type -TypeDefinition $cs\n"
        f"$okApp = [CrucibleLauncher.WindowShellHelper]::SetProcessAppId('{expected_app_id}')\n"
        "if (-not $okApp) { throw 'SetProcessAppId returned false' }\n"
        "$w = New-Object System.Windows.Window\n"
        "$w.Width = 100; $w.Height = 100; $w.ShowInTaskbar = $false\n"
        "$w.WindowStyle = 'None'; $w.AllowsTransparency = $true; $w.Opacity = 0\n"
        "$w.Left = -32000; $w.Top = -32000\n"
        "$helper = New-Object System.Windows.Interop.WindowInteropHelper($w)\n"
        "$hwnd = $helper.EnsureHandle()\n"
        "if ($hwnd -eq [IntPtr]::Zero) { throw 'EnsureHandle returned zero' }\n"
        "$icons = [CrucibleLauncher.WindowShellHelper]::ApplyWindowIdentity(\n"
        f"    $hwnd, '{expected_app_id}', 'Crucible', '{_psq(relaunch_cmd)}', '{_psq(str(ico_path))}', 0x000b0907\n"
        ")\n"
        "try {\n"
        "    if ($icons.Length -ne 2 -or $icons[0] -eq [IntPtr]::Zero -or $icons[1] -eq [IntPtr]::Zero) {\n"
        "        throw \"Expected non-zero small/big HICON handles, got $($icons[0]), $($icons[1])\"\n"
        "    }\n"
        "    $gotId = [CrucibleLauncher.WindowShellHelper]::GetWindowPropertyString($hwnd, [CrucibleLauncher.WindowShellHelper]::PID_APP_ID)\n"
        "    $gotName = [CrucibleLauncher.WindowShellHelper]::GetWindowPropertyString($hwnd, [CrucibleLauncher.WindowShellHelper]::PID_RELAUNCH_DISPLAY_NAME)\n"
        "    $gotIcon = [CrucibleLauncher.WindowShellHelper]::GetWindowPropertyString($hwnd, [CrucibleLauncher.WindowShellHelper]::PID_RELAUNCH_ICON)\n"
        "    $gotCmd = [CrucibleLauncher.WindowShellHelper]::GetWindowPropertyString($hwnd, [CrucibleLauncher.WindowShellHelper]::PID_RELAUNCH_COMMAND)\n"
        f"    if ($gotId -ne '{expected_app_id}') {{ throw \"AppId mismatch: $gotId\" }}\n"
        "    if ($gotName -ne 'Crucible') { throw \"DisplayName mismatch: $gotName\" }\n"
        f"    if ($gotIcon -ne '{_psq(str(ico_path))},0') {{ throw \"IconResource mismatch: $gotIcon\" }}\n"
        f"    if ($gotCmd -ne '{_psq(relaunch_cmd)}') {{ throw \"RelaunchCommand mismatch: $gotCmd\" }}\n"
        "    [CrucibleLauncher.WindowShellHelper]::ClearWindowIdentity($hwnd, $icons)\n"
        "    $afterId = [CrucibleLauncher.WindowShellHelper]::GetWindowPropertyString($hwnd, [CrucibleLauncher.WindowShellHelper]::PID_APP_ID)\n"
        "    if ($null -ne $afterId) { throw \"Expected AppId cleared to null, got $afterId\" }\n"
        "    if ($icons[0] -ne [IntPtr]::Zero -or $icons[1] -ne [IntPtr]::Zero) { throw 'Expected icon handles zeroed after clear' }\n"
        "    # Second clear must be idempotent\n"
        "    [CrucibleLauncher.WindowShellHelper]::ClearWindowIdentity($hwnd, $icons)\n"
        "} finally {\n"
        "    [CrucibleLauncher.WindowShellHelper]::ClearWindowIdentity($hwnd, $icons)\n"
        "    $w.Close()\n"
        "}\n"
        "Write-Output 'SHELL_IDENTITY_OK'\n",
        encoding="ascii",
    )
    res = subprocess.run(
        ["powershell.exe", "-STA", "-NoProfile", "-ExecutionPolicy", "Bypass", "-File", str(driver)],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert res.returncode == 0, f"Window shell identity test failed:\nSTDOUT:\n{res.stdout}\nSTDERR:\n{res.stderr}"
    assert "SHELL_IDENTITY_OK" in res.stdout
