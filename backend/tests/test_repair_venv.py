"""Tests for scripts/repair_venv.py (in-place moved-venv repair)."""
from __future__ import annotations

import os
import shutil
import subprocess
import sys
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import repair_venv  # noqa: E402


def _base_python() -> str:
    """Return the real base interpreter (outside any venv) for creating test venvs."""
    return getattr(sys, "_base_executable", sys.executable)


@pytest.mark.parametrize(
    ("cmd", "expected"),
    [
        (
            r"C:\Python312\python.exe -m venv --system-site-packages B:\Crucible\venv",
            r"B:\Crucible\venv",
        ),
        (
            r"C:\Program Files\Python 3.12\python.exe -m venv --without-pip C:\My Folder\Crucible\venv",
            r"C:\My Folder\Crucible\venv",
        ),
        (
            '/usr/bin/python3.12 -m venv --prompt="my env" --system-site-packages /home/u/My Apps/Crucible/venv',
            "/home/u/My Apps/Crucible/venv",
        ),
        ("not a venv command", None),
        ("", None),
    ],
)
def test_extract_command_venv_dir_handles_flags_and_spaces(cmd: str, expected: str | None) -> None:
    assert repair_venv.extract_command_venv_dir(cmd) == expected


def test_repair_moved_venv_preserves_site_packages(tmp_path: Path) -> None:
    base_py = _base_python()
    old_venv = tmp_path / "old dir" / "venv"
    new_venv = tmp_path / "new dir" / "venv"
    old_venv.parent.mkdir(parents=True)

    res = subprocess.run(
        [base_py, "-m", "venv", "--without-pip", str(old_venv)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr

    # Drop a marker package in site-packages to prove repair keeps installed packages
    sp = repair_venv.venv_site_packages_dir(old_venv)
    assert sp is not None
    (sp / "crucible_relocate_probe.py").write_text("VALUE = 42\n", encoding="utf-8")

    # Healthy at original location
    code_before, reason_before = repair_venv.check_venv(old_venv)
    assert code_before == 0, reason_before

    # Move the entire folder
    new_venv.parent.mkdir(parents=True)
    shutil.move(str(old_venv), str(new_venv))

    # Must detect the move as repairable (exit 2)
    code_moved, _ = repair_venv.check_venv(new_venv)
    assert code_moved == 2

    # Run --repair via the base interpreter CLI
    rep = subprocess.run(
        [base_py, str(SCRIPTS_DIR / "repair_venv.py"), "--repair", str(new_venv)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert rep.returncode == 0, f"STDOUT: {rep.stdout}\nSTDERR: {rep.stderr}"

    # Now healthy (exit 0) and site-packages survived intact
    code_after, reason_after = repair_venv.check_venv(new_venv)
    assert code_after == 0, reason_after

    venv_py = repair_venv.venv_python_path(new_venv)
    probe = subprocess.run(
        [str(venv_py), "-c", "import sys, crucible_relocate_probe as p; print(p.VALUE); print(sys.prefix)"],
        capture_output=True,
        text=True,
        timeout=30,
    )
    assert probe.returncode == 0, probe.stderr
    lines = [l.strip() for l in probe.stdout.splitlines() if l.strip()]
    assert lines[0] == "42"
    assert repair_venv._paths_equal(lines[1], new_venv)


def test_repair_refuses_incompatible_python_major_minor(tmp_path: Path) -> None:
    venv_dir = tmp_path / "moved_old_py" / "venv"
    sp = venv_dir / ("Lib/site-packages" if os.name == "nt" else "lib/python3.11/site-packages")
    sp.mkdir(parents=True)
    (venv_dir / "pyvenv.cfg").write_text(
        f"home = {tmp_path / 'missing'}\n"
        "include-system-site-packages = false\n"
        "version = 3.11.9\n"
        f"command = python -m venv {tmp_path / 'elsewhere' / 'venv'}\n",
        encoding="utf-8",
    )

    code, _ = repair_venv.check_venv(venv_dir)
    assert code == 1
    rep_code, _ = repair_venv.repair_venv(venv_dir)
    assert rep_code == 1
    assert sp.is_dir()


def test_check_venv_catches_stale_portable_python_home(tmp_path: Path) -> None:
    base_py = _base_python()
    venv_dir = tmp_path / "portable" / "venv"
    port_py = tmp_path / "portable" / "python"
    port_py.mkdir(parents=True)
    (port_py / ("python.exe" if os.name == "nt" else "python")).write_bytes(b"stub")

    res = subprocess.run(
        [base_py, "-m", "venv", "--without-pip", str(venv_dir)],
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert res.returncode == 0, res.stderr

    # Home in pyvenv.cfg points to base_py's dir, not port_py -> must report repairable (2)
    # when port_py contains a runnable matching Python; a non-runnable stub returns 1.
    code, reason = repair_venv.check_venv(venv_dir, portable_python=port_py)
    assert code == 1, reason


def test_format_posix_shebang_handles_spaces():
    plain = repair_venv._format_posix_shebang("/opt/crucible/venv/bin/python")
    assert plain == b"#!/opt/crucible/venv/bin/python\n"

    spaced = repair_venv._format_posix_shebang("/home/u/My Apps/Crucible/venv/bin/python")
    assert spaced.startswith(b"#!/bin/sh\n'''exec' '/home/u/My Apps/Crucible/venv/bin/python'")


@pytest.mark.parametrize(
    ("activate_body", "expected"),
    [
        # Python 3.11 / early 3.12 style
        (
            'VIRTUAL_ENV="/opt/crucible/venv"\nexport VIRTUAL_ENV\n',
            "/opt/crucible/venv",
        ),
        # Python 3.12.3 Ubuntu style: indented export + cygpath arm first
        (
            'case "$(uname)" in\n'
            "    CYGWIN*|MSYS*|MINGW*)\n"
            "        export VIRTUAL_ENV=$(cygpath /home/tom/Crucible/venv)\n"
            "        ;;\n"
            "    *)\n"
            "        export VIRTUAL_ENV=/home/tom/Crucible/venv\n"
            "        ;;\n"
            "esac\n",
            "/home/tom/Crucible/venv",
        ),
        # Python 3.12.7+ / 3.13 / 3.14 style with spaces (shlex.quote)
        (
            'case "$(uname)" in\n'
            "    CYGWIN*|MSYS*|MINGW*)\n"
            "        VIRTUAL_ENV=$(cygpath '/home/tom/My Apps/Crucible/venv')\n"
            "        export VIRTUAL_ENV\n"
            "        ;;\n"
            "    *)\n"
            "        export VIRTUAL_ENV='/home/tom/My Apps/Crucible/venv'\n"
            "        ;;\n"
            "esac\n",
            "/home/tom/My Apps/Crucible/venv",
        ),
        # Embedded single quote produced by shlex.quote
        (
            "    export VIRTUAL_ENV='/home/tom/it'\"'\"'s app/venv'\n",
            "/home/tom/it's app/venv",
        ),
        # Commented line before real assignment
        (
            "# VIRTUAL_ENV=/wrong/path\n    export VIRTUAL_ENV=/real/path/venv\n",
            "/real/path/venv",
        ),
        # Only cygpath command substitution -> None
        (
            "    export VIRTUAL_ENV=$(cygpath /home/tom/Crucible/venv)\n",
            None,
        ),
        # Missing VIRTUAL_ENV -> None
        (
            "# empty activate\nPATH=/usr/bin\n",
            None,
        ),
    ],
)
def test_posix_activate_venv_dir_parses_all_python_formats(
    tmp_path: Path, activate_body: str, expected: str | None
) -> None:
    venv_dir = tmp_path / "v"
    (venv_dir / "bin").mkdir(parents=True)
    (venv_dir / "bin" / "activate").write_text(activate_body, encoding="utf-8")
    assert repair_venv._posix_activate_venv_dir(venv_dir) == expected
