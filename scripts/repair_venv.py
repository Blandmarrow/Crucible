#!/usr/bin/env python3
"""Check and repair a moved Crucible Python virtual environment in place.

Stdlib only (runs under the base Python interpreter before the venv itself may be
runnable). Preserves `site-packages` (PyTorch, transformers, SAM2/SAM3, etc.) so
moving a Crucible folder does not force a multi-gigabyte reinstall.

Usage:
    python scripts/repair_venv.py --check <venv_dir> [--portable-python <python_dir>]
    python scripts/repair_venv.py --repair <venv_dir> [--portable-python <python_dir>]

Exit codes:
    --check:
        0  venv is healthy and matches <venv_dir>
        2  venv was moved or has stale paths, and can be repaired in place
        1  venv is missing, incompatible, or unrepairable (run full Setup)
    --repair:
        0  venv repaired (or already healthy) and verified
        1  repair failed or base Python is incompatible (run full Setup)
"""
from __future__ import annotations

import argparse
import os
import re
import shlex
import subprocess
import sys
from pathlib import Path

_IS_WIN = os.name == "nt"
_FOLD_CASE = sys.platform in ("win32", "darwin")

_VENV_BOOL_FLAGS = frozenset({
    "--symlinks",
    "--copies",
    "--without-pip",
    "--system-site-packages",
    "--clear",
    "--upgrade",
    "--upgrade-deps",
})

# Inline script executed inside the repaired venv Python to regenerate console/gui
# script wrappers (pip.exe, alembic.exe, uvicorn.exe, etc.) via pip's bundled
# distlib ScriptMaker. Strictly scoped to the venv's own site-packages so
# --system-site-packages never copies global system CLIs into venv/Scripts.
_REFRESH_SCRIPTS_CODE = r"""
import importlib.metadata as im
import sys
from pathlib import Path

sp_path = sys.argv[1]
try:
    from pip._vendor.distlib.scripts import ScriptMaker
except Exception:
    sys.exit(0)

scripts_dir = Path(sys.executable).parent
maker = ScriptMaker(None, str(scripts_dir))
maker.executable = sys.executable
maker.clobber = True
maker.variants = {""}

seen_console = set()
seen_gui = set()
errors = 0

for dist in im.distributions(path=[sp_path]):
    for ep in dist.entry_points:
        if ep.group == "console_scripts" and ep.name not in seen_console:
            seen_console.add(ep.name)
            try:
                maker.make(f"{ep.name} = {ep.value}")
            except Exception as exc:
                errors += 1
                print(f"warning: could not refresh console script {ep.name}: {exc}", file=sys.stderr)
        elif ep.group == "gui_scripts" and ep.name not in seen_gui:
            seen_gui.add(ep.name)
            try:
                maker.make(f"{ep.name} = {ep.value}", {"gui": True})
            except Exception as exc:
                errors += 1
                print(f"warning: could not refresh gui script {ep.name}: {exc}", file=sys.stderr)

sys.exit(0 if errors == 0 else 2)
"""


def _norm_path_key(p: str | Path) -> str:
    """Normalize a path string for equality comparison without requiring it to exist."""
    s = os.path.normpath(os.path.abspath(str(p)))
    return s.casefold() if _FOLD_CASE else s


def _paths_equal(a: str | Path, b: str | Path) -> bool:
    if _norm_path_key(a) == _norm_path_key(b):
        return True
    try:
        return os.path.samefile(a, b)
    except OSError:
        return False


def parse_pyvenv_cfg(cfg_path: Path) -> dict[str, str]:
    data: dict[str, str] = {}
    if not cfg_path.is_file():
        return data
    for line in cfg_path.read_text(encoding="utf-8", errors="replace").splitlines():
        if "=" not in line:
            continue
        key, val = line.split("=", 1)
        data[key.strip().lower()] = val.strip()
    return data


def extract_command_venv_dir(command_value: str) -> str | None:
    """Extract the target env_dir from pyvenv.cfg's `command = ... -m venv [flags] <dir>`.

    Handles spaces inside both the Python path and the target venv path.
    """
    if not command_value:
        return None
    m = re.search(r"\s-m\s+venv\s+(.+)$", command_value)
    if not m:
        return None
    rest = m.group(1).strip()
    while rest:
        if rest.startswith('--prompt="'):
            end = rest.find('"', len('--prompt="'))
            if end == -1:
                return None
            rest = rest[end + 1:].lstrip()
            continue
        matched_flag = False
        for flag in _VENV_BOOL_FLAGS:
            if rest == flag:
                return None
            if rest.startswith(flag + " "):
                rest = rest[len(flag):].lstrip()
                matched_flag = True
                break
        if not matched_flag:
            break
    return rest or None


def parse_major_minor(version_str: str) -> tuple[int, int] | None:
    m = re.match(r"^\s*(\d+)\.(\d+)", version_str or "")
    if not m:
        return None
    return int(m.group(1)), int(m.group(2))


def is_stable_312_plus(version_output: str) -> bool:
    if re.search(r"[0-9](a|b|rc)[0-9]", version_output):
        return False
    m = re.search(r"Python\s+(\d+)\.(\d+)", version_output)
    if not m:
        return False
    maj, min_ = int(m.group(1)), int(m.group(2))
    return maj > 3 or (maj == 3 and min_ >= 12)


def _probe_python_exe(py_exe: Path) -> tuple[bool, tuple[int, int] | None, str]:
    """Run `<py_exe> --version` and return (is_stable_312_plus, (maj, min), output)."""
    if not py_exe.is_file():
        return False, None, ""
    try:
        res = subprocess.run(
            [str(py_exe), "--version"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired):
        return False, None, ""
    out = ((res.stdout or "") + (res.stderr or "")).strip()
    if res.returncode != 0 or not is_stable_312_plus(out):
        return False, None, out
    m = re.search(r"Python\s+(\d+)\.(\d+)", out)
    mm = (int(m.group(1)), int(m.group(2))) if m else None
    return True, mm, out


def _resolve_target_base_python(portable_python: Path | None) -> tuple[Path | None, tuple[int, int] | None]:
    """Return `(base_python_exe, (major, minor))` to use for `--repair`.

    When `--portable-python` is supplied, always resolves to `<portable_python>/python[.exe]`
    so repairing never accidentally binds a portable venv to a system Python.
    """
    if portable_python is not None:
        port_dir = Path(os.path.abspath(str(portable_python)))
        exe = port_dir / ("python.exe" if _IS_WIN else "python")
        if _paths_equal(exe, sys.executable):
            vi = sys.version_info
            if vi.releaselevel == "final" and (vi.major > 3 or (vi.major == 3 and vi.minor >= 12)):
                return exe, (vi.major, vi.minor)
            return None, None
        ok, mm, _ = _probe_python_exe(exe)
        return (exe, mm) if ok else (None, None)

    vi = sys.version_info
    if vi.releaselevel != "final" or not (vi.major > 3 or (vi.major == 3 and vi.minor >= 12)):
        return None, None
    return Path(sys.executable), (vi.major, vi.minor)


def venv_python_path(venv_dir: Path) -> Path:
    if _IS_WIN:
        return venv_dir / "Scripts" / "python.exe"
    return venv_dir / "bin" / "python"


def venv_site_packages_dir(venv_dir: Path) -> Path | None:
    if _IS_WIN:
        sp = venv_dir / "Lib" / "site-packages"
        return sp if sp.is_dir() else None
    lib_dir = venv_dir / "lib"
    if not lib_dir.is_dir():
        return None
    for child in sorted(lib_dir.iterdir()):
        if child.is_dir() and child.name.startswith("python"):
            sp = child / "site-packages"
            if sp.is_dir():
                return sp
    return None


_POSIX_VIRTUAL_ENV_RE = re.compile(r"^\s*(?:export\s+)?VIRTUAL_ENV=(.+?)\s*$")


def _posix_activate_venv_dir(venv_dir: Path) -> str | None:
    act = venv_dir / "bin" / "activate"
    if not act.is_file():
        return None
    text = act.read_text(encoding="utf-8", errors="replace")
    for line in text.splitlines():
        stripped = line.lstrip()
        if not stripped or stripped.startswith("#"):
            continue
        m = _POSIX_VIRTUAL_ENV_RE.match(line)
        if not m:
            continue
        rhs = m.group(1).strip()
        # Skip command-substitution branches such as CYGWIN/MSYS `$(cygpath ...)`.
        if rhs.startswith(("$(", '"$(', "`", '"`')):
            continue
        try:
            parts = shlex.split(rhs, posix=True)
        except ValueError:
            continue
        if len(parts) == 1 and parts[0]:
            return parts[0]
    return None


def _base_python_matches_cfg(
    cfg: dict[str, str],
    venv_dir: Path,
    base_mm: tuple[int, int] | None,
) -> bool:
    if base_mm is None:
        return False
    cfg_mm = parse_major_minor(cfg.get("version", ""))
    if cfg_mm is not None:
        return cfg_mm == base_mm
    # Older venvs without a version= line: infer from POSIX lib/pythonX.Y when present
    if not _IS_WIN:
        sp = venv_site_packages_dir(venv_dir)
        if sp is not None:
            m = re.match(r"^python(\d+)\.(\d+)$", sp.parent.name)
            if m:
                return (int(m.group(1)), int(m.group(2))) == base_mm
    return False


def check_venv(venv_dir: Path, portable_python: Path | None = None) -> tuple[int, str]:
    """Inspect `<venv_dir>`. Returns `(exit_code, reason)`.

    0 = healthy and at current path
    2 = moved or stale-but-repairable (site-packages preserved)
    1 = missing, broken, or incompatible (requires full Setup)
    """
    venv_dir = Path(os.path.abspath(str(venv_dir)))
    cfg_path = venv_dir / "pyvenv.cfg"
    if not venv_dir.is_dir() or not cfg_path.is_file():
        return 1, "venv or pyvenv.cfg missing"

    sp = venv_site_packages_dir(venv_dir)
    if sp is None:
        return 1, "site-packages directory missing"

    cfg = parse_pyvenv_cfg(cfg_path)
    if not cfg:
        return 1, "pyvenv.cfg is empty or unreadable"

    stale_reasons: list[str] = []

    if portable_python is not None:
        port_dir = Path(os.path.abspath(str(portable_python)))
        if not (port_dir / ("python.exe" if _IS_WIN else "python")).is_file():
            return 1, f"portable Python not found at {port_dir}"
        cfg_home = cfg.get("home", "")
        if not cfg_home or not _paths_equal(cfg_home, port_dir):
            stale_reasons.append(f"pyvenv.cfg home ({cfg_home!r}) does not match portable python ({port_dir})")

    cmd_dir = extract_command_venv_dir(cfg.get("command", ""))
    if cmd_dir and not _paths_equal(cmd_dir, venv_dir):
        stale_reasons.append(f"pyvenv.cfg command path ({cmd_dir!r}) does not match current venv ({venv_dir})")

    if not _IS_WIN:
        act_dir = _posix_activate_venv_dir(venv_dir)
        if not act_dir:
            stale_reasons.append("bin/activate missing VIRTUAL_ENV")
        elif not _paths_equal(act_dir, venv_dir):
            stale_reasons.append(f"bin/activate VIRTUAL_ENV ({act_dir!r}) does not match current venv ({venv_dir})")
    else:
        if not (venv_dir / "Scripts" / "Activate.ps1").is_file():
            stale_reasons.append("Scripts/Activate.ps1 missing")

    venv_py = venv_python_path(venv_dir)
    py_ok, _mm, py_out = _probe_python_exe(venv_py)

    if not stale_reasons and py_ok:
        return 0, f"healthy ({py_out})"

    if not py_ok and not stale_reasons:
        stale_reasons.append("venv python executable did not run")

    base_exe, base_mm = _resolve_target_base_python(portable_python)
    if base_exe is not None and _base_python_matches_cfg(cfg, venv_dir, base_mm):
        return 2, "; ".join(stale_reasons)

    return 1, f"incompatible base Python for repair ({'; '.join(stale_reasons)})"


def _clear_stale_python_links(venv_dir: Path, base_mm: tuple[int, int]) -> None:
    """Remove stale/broken python symlinks so `python -m venv` can recreate them cleanly."""
    if _IS_WIN:
        py = venv_dir / "Scripts" / "python.exe"
        if py.is_symlink() and not py.exists():
            py.unlink(missing_ok=True)
        return
    bin_dir = venv_dir / "bin"
    if not bin_dir.is_dir():
        return
    for name in ("python", "python3", f"python{base_mm[0]}.{base_mm[1]}"):
        p = bin_dir / name
        if p.is_symlink():
            p.unlink(missing_ok=True)


def _format_posix_shebang(new_py: str) -> bytes:
    """Build a POSIX shebang that stays valid even when `new_py` contains spaces."""
    if any(ch.isspace() for ch in new_py) or len(new_py) > 120:
        quoted = new_py.replace("'", "'\"'\"'")
        return f"#!/bin/sh\n'''exec' '{quoted}' \"$0\" \"$@\"\n' '''\n".encode("utf-8")
    return f"#!{new_py}\n".encode("utf-8")


def rewrite_posix_shebangs(venv_dir: Path, old_venv_dir: str | None) -> int:
    """Fallback for POSIX bin/* scripts whose shebang still names the old venv.

    Handles both single-line `#!<old>/bin/python` and distlib's multi-line
    `#!/bin/sh\\n'''exec' '<old>/bin/python' ...` wrapper for paths with spaces.
    """
    if _IS_WIN or not old_venv_dir:
        return 0
    bin_dir = venv_dir / "bin"
    if not bin_dir.is_dir():
        return 0
    new_py = str(venv_python_path(venv_dir))
    new_header = _format_posix_shebang(new_py)
    old_prefix = (old_venv_dir.rstrip("/") + "/bin/python").encode("utf-8")
    rewritten = 0
    for child in bin_dir.iterdir():
        if not child.is_file() or child.is_symlink():
            continue
        if child.name.startswith(("activate", "Activate", "python")):
            continue
        try:
            raw = child.read_bytes()
        except OSError:
            continue
        if not raw.startswith(b"#!"):
            continue
        nl1 = raw.find(b"\n")
        if nl1 == -1:
            continue
        first = raw[: nl1 + 1]
        if old_prefix in first:
            child.write_bytes(new_header + raw[nl1 + 1:])
            rewritten += 1
            continue
        # Distlib space-safe 3-line header:
        #   #!/bin/sh
        #   '''exec' '<old>/bin/python' "$0" "$@"
        #   ' '''
        if first.strip() == b"#!/bin/sh":
            rest = raw[nl1 + 1:]
            nl2 = rest.find(b"\n")
            if nl2 != -1:
                line2 = rest[: nl2 + 1]
                if line2.startswith(b"'''exec'") and old_prefix in line2:
                    rest2 = rest[nl2 + 1:]
                    nl3 = rest2.find(b"\n")
                    if nl3 != -1 and rest2[: nl3 + 1].strip() == b"' '''":
                        child.write_bytes(new_header + rest2[nl3 + 1:])
                        rewritten += 1
    return rewritten


def repair_venv(venv_dir: Path, portable_python: Path | None = None) -> tuple[int, str]:
    """Repair a moved/stale venv in place while keeping `site-packages`."""
    venv_dir = Path(os.path.abspath(str(venv_dir)))
    code, reason = check_venv(venv_dir, portable_python=portable_python)
    if code == 0:
        return 0, f"venv already healthy ({reason})"
    if code != 2:
        return 1, f"cannot repair venv in place: {reason}"

    base_exe, base_mm = _resolve_target_base_python(portable_python)
    if base_exe is None or base_mm is None:
        return 1, "cannot repair venv in place: compatible base Python not found"

    cfg = parse_pyvenv_cfg(venv_dir / "pyvenv.cfg")
    old_venv_dir = extract_command_venv_dir(cfg.get("command", ""))
    if not old_venv_dir and not _IS_WIN:
        old_venv_dir = _posix_activate_venv_dir(venv_dir)
    include_sys = (
        False
        if portable_python is not None
        else cfg.get("include-system-site-packages", "false").lower() == "true"
    )

    _clear_stale_python_links(venv_dir, base_mm)

    cmd = [str(base_exe), "-m", "venv", "--without-pip"]
    if include_sys:
        cmd.append("--system-site-packages")
    cmd.append(str(venv_dir))

    try:
        res = subprocess.run(cmd, capture_output=True, text=True, timeout=60)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"venv recreation failed: {exc}"
    if res.returncode != 0:
        err = (res.stderr or res.stdout or "").strip()
        return 1, f"venv recreation failed: {err}"

    # Refresh console/gui script wrappers strictly for packages installed inside this venv
    venv_py = venv_python_path(venv_dir)
    sp = venv_site_packages_dir(venv_dir)
    if sp is not None:
        try:
            ref = subprocess.run(
                [str(venv_py), "-c", _REFRESH_SCRIPTS_CODE, str(sp)],
                capture_output=True,
                text=True,
                timeout=60,
            )
            if ref.returncode not in (0, 2) and ref.stderr:
                print(f"warning: script wrapper refresh failed: {ref.stderr.strip()}", file=sys.stderr)
        except (OSError, subprocess.TimeoutExpired) as exc:
            print(f"warning: script wrapper refresh failed: {exc}", file=sys.stderr)
    rewrite_posix_shebangs(venv_dir, old_venv_dir)

    # Final verification: check_venv + confirm sys.prefix matches venv_dir
    after_code, after_reason = check_venv(venv_dir, portable_python=portable_python)
    if after_code != 0:
        return 1, f"post-repair check failed: {after_reason}"

    try:
        pref = subprocess.run(
            [str(venv_py), "-c", "import sys; print(sys.prefix)"],
            capture_output=True,
            text=True,
            timeout=15,
        )
    except (OSError, subprocess.TimeoutExpired) as exc:
        return 1, f"repaired venv python could not run: {exc}"
    if pref.returncode != 0 or not _paths_equal(pref.stdout.strip(), venv_dir):
        return 1, f"repaired venv sys.prefix mismatch: {pref.stdout.strip()!r}"

    return 0, f"repaired venv at {venv_dir} (existing packages preserved)"


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Check or repair a moved Crucible venv in place.")
    mode = parser.add_mutually_exclusive_group(required=True)
    mode.add_argument("--check", action="store_true", help="Exit 0=healthy, 2=moved/repairable, 1=broken")
    mode.add_argument("--repair", action="store_true", help="Repair moved venv in place, keeping site-packages")
    parser.add_argument("venv_dir", type=Path, help="Path to the venv directory")
    parser.add_argument(
        "--portable-python",
        type=Path,
        default=None,
        help="Path to bundled portable python/ directory (Windows portable installs)",
    )
    parser.add_argument("--quiet", action="store_true", help="Suppress status output")
    args = parser.parse_args(argv)

    if args.check:
        code, msg = check_venv(args.venv_dir, portable_python=args.portable_python)
    else:
        code, msg = repair_venv(args.venv_dir, portable_python=args.portable_python)

    if not args.quiet:
        stream = sys.stderr if code == 1 else sys.stdout
        print(msg, file=stream)
    return code


if __name__ == "__main__":
    raise SystemExit(main())
