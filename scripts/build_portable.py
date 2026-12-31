#!/usr/bin/env python3
"""Build and verify Crucible's Windows portable release archive.

Produces `Crucible-vX.Y.Z-windows-portable.zip` and a companion `.sha256` file
containing a pinned standalone Windows Python 3.12 runtime, the pre-built
`frontend/dist` SPA bundle, runtime scripts (including `scripts/launcher.ps1`),
and backend source - so Windows users can unzip and double-click `Crucible.bat`
with no Git, Python, or Node.js installed.

Stdlib only. Run from the repository root:

    python scripts/build_portable.py [--version vX.Y.Z] [--output-dir dist]
    python scripts/build_portable.py --verify dist/Crucible-vX.Y.Z-windows-portable.zip
"""
from __future__ import annotations

import argparse
import datetime
import hashlib
import json
import os
import re
import shutil
import sys
import tarfile
import tempfile
import urllib.request
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent

# Pinned astral-sh/python-build-standalone Windows x64 runtime (install_only_stripped).
# Verified by SHA-256 before extraction so builds are reproducible and tamper-checked.
PYTHON_TAG = "20261215"
PYTHON_VERSION = "3.12.16"
PYTHON_FILENAME = f"cpython-{PYTHON_VERSION}+{PYTHON_TAG}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
PYTHON_URL = (
    f"https://github.com/astral-sh/python-build-standalone/releases/download/"
    f"{PYTHON_TAG}/cpython-{PYTHON_VERSION}%2B{PYTHON_TAG}-x86_64-pc-windows-msvc-install_only_stripped.tar.gz"
)
PYTHON_SHA256 = "51ce1061f62891598a63d3adefd55d4e6381ac82f2d2dbc7fe352511789831da"

ARCHIVE_TOP = "Crucible"

# Explicit allowlist of runtime files under scripts/ and repo root.
RUNTIME_SCRIPTS = (
    "scripts/launcher.ps1",
    "scripts/bind_host.py",
    "scripts/repair_venv.py",
    "scripts/splash_server.py",
    "scripts/splash.html",
)

ROOT_FILES = (
    "Crucible.bat",
    "manage.ps1",
    "README.md",
    "LICENSE",
    "THIRD_PARTY_NOTICES.md",
    ".env.example",
)

SPLASH_AND_ICON_FILES = (
    "frontend/public/favicon.svg",
    "docs/images/Crucible Logo Animated.html",
    "docs/images/icons/crucible-icon-16.png",
    "docs/images/icons/crucible-icon-32.png",
    "docs/images/icons/crucible-icon-256.png",
    "docs/images/icons/crucible.ico",
)

BACKEND_EXCLUDED_DIRS = {"__pycache__", "tests", "scripts", ".pytest_cache", ".ruff_cache", ".mypy_cache"}
BACKEND_EXCLUDED_FILES = {"requirements-ci.txt", "requirements-dev.txt", "_dev_reload_trigger.py"}
IGNORED_SUFFIXES = {".pyc", ".pyo"}

REQUIRED_ARCHIVE_MEMBERS = (
    f"{ARCHIVE_TOP}/.portable",
    f"{ARCHIVE_TOP}/Crucible.bat",
    f"{ARCHIVE_TOP}/manage.ps1",
    f"{ARCHIVE_TOP}/LICENSE",
    f"{ARCHIVE_TOP}/THIRD_PARTY_NOTICES.md",
    f"{ARCHIVE_TOP}/python/python.exe",
    f"{ARCHIVE_TOP}/backend/main.py",
    f"{ARCHIVE_TOP}/backend/alembic.ini",
    f"{ARCHIVE_TOP}/backend/version.py",
    f"{ARCHIVE_TOP}/backend/requirements.txt",
    f"{ARCHIVE_TOP}/frontend/dist/index.html",
    f"{ARCHIVE_TOP}/frontend/public/favicon.svg",
    f"{ARCHIVE_TOP}/scripts/launcher.ps1",
    f"{ARCHIVE_TOP}/scripts/bind_host.py",
    f"{ARCHIVE_TOP}/scripts/repair_venv.py",
    f"{ARCHIVE_TOP}/scripts/splash_server.py",
    f"{ARCHIVE_TOP}/scripts/splash.html",
    f"{ARCHIVE_TOP}/docs/images/Crucible Logo Animated.html",
    f"{ARCHIVE_TOP}/docs/images/icons/crucible-icon-256.png",
    f"{ARCHIVE_TOP}/docs/images/icons/crucible.ico",
)

FORBIDDEN_PREFIXES = (
    f"{ARCHIVE_TOP}/.git/",
    f"{ARCHIVE_TOP}/venv/",
    f"{ARCHIVE_TOP}/civenv/",
    f"{ARCHIVE_TOP}/data/",
    f"{ARCHIVE_TOP}/backups/",
    f"{ARCHIVE_TOP}/models/",
    f"{ARCHIVE_TOP}/models_cache/",
    f"{ARCHIVE_TOP}/frontend/node_modules/",
    f"{ARCHIVE_TOP}/frontend/src/",
    f"{ARCHIVE_TOP}/frontend/e2e/",
    f"{ARCHIVE_TOP}/backend/tests/",
    f"{ARCHIVE_TOP}/docs/dev/",
)

FORBIDDEN_EXACT = {
    f"{ARCHIVE_TOP}/.env",
    f"{ARCHIVE_TOP}/dataset_manager.db",
    f"{ARCHIVE_TOP}/dataset_manager.db-wal",
    f"{ARCHIVE_TOP}/dataset_manager.db-shm",
    f"{ARCHIVE_TOP}/backend/requirements-ci.txt",
    f"{ARCHIVE_TOP}/backend/requirements-dev.txt",
}

FORBIDDEN_DIR_SEGMENTS = {"__pycache__", ".pytest_cache", ".ruff_cache", ".mypy_cache"}


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with path.open("rb") as fh:
        for chunk in iter(lambda: fh.read(1024 * 1024), b""):
            h.update(chunk)
    return h.hexdigest()


def read_repo_version(root: Path) -> str:
    ver_file = root / "backend" / "version.py"
    text = ver_file.read_text(encoding="utf-8")
    m = re.search(r'__version__\s*=\s*"([^"]+)"', text)
    if not m:
        raise ValueError(f"Could not find __version__ in {ver_file}")
    return m.group(1).strip()


def _safe_extract_tar(tar: tarfile.TarFile, dest: Path) -> None:
    dest_resolved = dest.resolve()
    for member in tar.getmembers():
        if member.issym() or member.islnk():
            raise ValueError(f"Refusing link entry in Python archive: {member.name}")
        target = (dest_resolved / member.name).resolve()
        if not target.is_relative_to(dest_resolved):
            raise ValueError(f"Path traversal in Python archive: {member.name}")
    try:
        tar.extractall(dest_resolved, filter="data")
    except TypeError:
        tar.extractall(dest_resolved)


def download_and_extract_python(dest_dir: Path, cache_dir: Path | None = None) -> Path:
    """Download the pinned standalone Python 3.12 tarball, verify SHA-256, and extract."""
    if cache_dir is not None:
        cache_dir.mkdir(parents=True, exist_ok=True)
        tarball = cache_dir / PYTHON_FILENAME
    else:
        tarball = dest_dir / PYTHON_FILENAME

    if not tarball.exists():
        print(f"Downloading standalone Python {PYTHON_VERSION} ({PYTHON_TAG})...")
        part_path = tarball.with_name(f"{tarball.name}.part")
        try:
            req = urllib.request.Request(PYTHON_URL, headers={"User-Agent": "Crucible-Builder"})
            with urllib.request.urlopen(req, timeout=120) as resp, part_path.open("wb") as out:
                shutil.copyfileobj(resp, out)
            actual = sha256_file(part_path)
            if actual.lower() != PYTHON_SHA256.lower():
                raise ValueError(
                    f"SHA-256 mismatch for {tarball.name}: expected {PYTHON_SHA256}, got {actual}"
                )
            part_path.replace(tarball)
        except Exception:
            if part_path.exists():
                part_path.unlink()
            raise
    else:
        actual = sha256_file(tarball)
        if actual.lower() != PYTHON_SHA256.lower():
            tarball.unlink()
            raise ValueError(
                f"Cached {tarball.name} failed SHA-256 (deleted): expected {PYTHON_SHA256}, got {actual}"
            )

    extract_root = dest_dir / "python_extracted"
    if extract_root.exists():
        shutil.rmtree(extract_root)
    extract_root.mkdir(parents=True)

    with tarfile.open(tarball, "r:gz") as tar:
        _safe_extract_tar(tar, extract_root)

    python_dir = extract_root / "python"
    if not (python_dir / "python.exe").is_file():
        raise FileNotFoundError(f"Expected python.exe inside {python_dir}")
    return python_dir


def _add_file(zf: zipfile.ZipFile, src: Path, arcname: str) -> None:
    if not src.is_file():
        raise FileNotFoundError(f"Required file missing: {src}")
    zf.write(src, arcname=arcname)


def _add_tree(
    zf: zipfile.ZipFile,
    src_dir: Path,
    arc_prefix: str,
    *,
    excluded_dirs: set[str] | None = None,
    excluded_files: set[str] | None = None,
) -> None:
    excluded_dirs = excluded_dirs or set()
    excluded_files = excluded_files or set()
    for dirpath, dirnames, filenames in os.walk(src_dir):
        dirnames[:] = sorted(d for d in dirnames if d not in excluded_dirs)
        cur = Path(dirpath)
        rel_dir = cur.relative_to(src_dir)
        for fname in sorted(filenames):
            if fname in excluded_files:
                continue
            fpath = cur / fname
            if fpath.suffix.lower() in IGNORED_SUFFIXES:
                continue
            rel = (rel_dir / fname).as_posix() if str(rel_dir) != "." else fname
            zf.write(fpath, arcname=f"{arc_prefix}/{rel}")


def build_portable_zip(
    root: Path,
    output_dir: Path,
    *,
    version: str | None = None,
    python_dir: Path | None = None,
    cache_dir: Path | None = None,
) -> tuple[Path, Path]:
    """Assemble Crucible-vX.Y.Z-windows-portable.zip and its .sha256 sidecar."""
    repo_ver = read_repo_version(root)
    if version:
        clean_arg = version.lstrip("vV")
        if clean_arg != repo_ver:
            raise ValueError(
                f"Requested version {version!r} does not match backend/version.py ({repo_ver!r})"
            )

    dist_index = root / "frontend" / "dist" / "index.html"
    if not dist_index.is_file():
        raise FileNotFoundError(
            f"Pre-built frontend not found at {dist_index}. Run `npm run build` in frontend/ first."
        )

    output_dir.mkdir(parents=True, exist_ok=True)
    zip_name = f"Crucible-v{repo_ver}-windows-portable.zip"
    zip_path = output_dir / zip_name
    sha_path = output_dir / f"{zip_name}.sha256"

    with tempfile.TemporaryDirectory(prefix="crucible-portable-") as tmp:
        tmp_path = Path(tmp)
        resolved_python = python_dir
        if resolved_python is None:
            resolved_python = download_and_extract_python(tmp_path, cache_dir=cache_dir)
        elif not (resolved_python / "python.exe").is_file():
            raise FileNotFoundError(f"Expected python.exe in {resolved_python}")

        portable_meta = {
            "version": repo_ver,
            "python_version": PYTHON_VERSION,
            "python_tag": PYTHON_TAG,
            "built_at": datetime.datetime.now(datetime.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ"),
        }

        with zipfile.ZipFile(zip_path, "w", compression=zipfile.ZIP_DEFLATED, compresslevel=6) as zf:
            # 1. Portable marker
            zf.writestr(f"{ARCHIVE_TOP}/.portable", json.dumps(portable_meta, indent=2) + "\n")

            # 2. Root files (normalise Crucible.bat to CRLF for Windows cmd.exe)
            for rel in ROOT_FILES:
                src = root / rel
                if rel == "Crucible.bat":
                    if not src.is_file():
                        raise FileNotFoundError(f"Required file missing: {src}")
                    bat_text = src.read_text(encoding="utf-8").replace("\r\n", "\n").replace("\n", "\r\n")
                    zf.writestr(f"{ARCHIVE_TOP}/{rel}", bat_text.encode("ascii"))
                else:
                    _add_file(zf, src, f"{ARCHIVE_TOP}/{rel}")

            # 3. Runtime scripts
            for rel in RUNTIME_SCRIPTS:
                _add_file(zf, root / rel, f"{ARCHIVE_TOP}/{rel}")

            # 4. Splash mark & icons
            for rel in SPLASH_AND_ICON_FILES:
                _add_file(zf, root / rel, f"{ARCHIVE_TOP}/{rel}")

            # 5. User-facing docs/*.md (top-level docs only, never docs/dev/)
            docs_dir = root / "docs"
            if docs_dir.is_dir():
                for md in sorted(docs_dir.glob("*.md")):
                    _add_file(zf, md, f"{ARCHIVE_TOP}/docs/{md.name}")

            # 6. Backend source
            _add_tree(
                zf,
                root / "backend",
                f"{ARCHIVE_TOP}/backend",
                excluded_dirs=BACKEND_EXCLUDED_DIRS,
                excluded_files=BACKEND_EXCLUDED_FILES,
            )

            # 7. Pre-built frontend/dist
            _add_tree(zf, root / "frontend" / "dist", f"{ARCHIVE_TOP}/frontend/dist")

            # 8. Optional ComfyUI bridge extension
            bridge_dir = root / "extras" / "ComfyUI-CrucibleBridge"
            if bridge_dir.is_dir():
                _add_tree(
                    zf,
                    bridge_dir,
                    f"{ARCHIVE_TOP}/extras/ComfyUI-CrucibleBridge",
                    excluded_dirs={"__pycache__"},
                )

            # 9. Standalone Python 3.12 runtime
            _add_tree(zf, resolved_python, f"{ARCHIVE_TOP}/python", excluded_dirs={"__pycache__"})

    digest = sha256_file(zip_path)
    sha_path.write_text(f"{digest}  {zip_name}\n", encoding="utf-8")
    return zip_path, sha_path


def verify_portable_zip(zip_path: Path) -> list[str]:
    """Validate structure, required files, and absence of forbidden files in a portable zip."""
    errors: list[str] = []
    if not zip_path.is_file():
        return [f"Archive does not exist: {zip_path}"]

    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())

        for req in REQUIRED_ARCHIVE_MEMBERS:
            if req not in names:
                errors.append(f"Missing required entry: {req}")

        for name in sorted(names):
            if "\\" in name or name.startswith("/") or re.match(r"^[A-Za-z]:", name):
                errors.append(f"Unsafe entry path: {name}")
                continue
            parts = name.split("/")
            if ".." in parts or parts[0] != ARCHIVE_TOP:
                errors.append(f"Entry escapes {ARCHIVE_TOP}/ root: {name}")
                continue
            if any(seg in FORBIDDEN_DIR_SEGMENTS for seg in parts):
                errors.append(f"Forbidden cache directory present: {name}")
                continue
            if any(name.endswith(suf) for suf in IGNORED_SUFFIXES):
                errors.append(f"Forbidden bytecode file present: {name}")
                continue
            if name in FORBIDDEN_EXACT or name.endswith(".db") or name.endswith(".db-wal") or name.endswith(".db-shm"):
                errors.append(f"Forbidden file present: {name}")
            for prefix in FORBIDDEN_PREFIXES:
                if name.startswith(prefix):
                    errors.append(f"Forbidden path present: {name}")
                    break

        if f"{ARCHIVE_TOP}/.portable" in names:
            try:
                meta = json.loads(zf.read(f"{ARCHIVE_TOP}/.portable").decode("utf-8"))
                for key in ("version", "python_version", "python_tag"):
                    if not meta.get(key):
                        errors.append(f".portable missing key: {key}")
            except Exception as exc:
                errors.append(f".portable is not valid JSON: {exc}")

    sha_path = zip_path.with_name(f"{zip_path.name}.sha256")
    if sha_path.is_file():
        tokens = sha_path.read_text(encoding="utf-8").strip().split()
        if not tokens or not re.fullmatch(r"[0-9a-fA-F]{64}", tokens[0]):
            errors.append(f"SHA-256 sidecar is empty or malformed: {sha_path.name}")
        else:
            expected = tokens[0].lower()
            actual = sha256_file(zip_path).lower()
            if expected != actual:
                errors.append(f"SHA-256 sidecar mismatch: expected {expected}, got {actual}")

    return errors


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description="Build or verify Crucible Windows portable zip.")
    parser.add_argument("--version", help="Expected release version/tag (e.g. v1.6.1). Must match backend/version.py.")
    parser.add_argument("--output-dir", type=Path, default=ROOT / "dist", help="Output directory (default: dist/).")
    parser.add_argument("--python-dir", type=Path, default=None, help="Use an already-extracted standalone python/ directory.")
    parser.add_argument("--cache-dir", type=Path, default=None, help="Cache directory for downloaded Python tarball.")
    parser.add_argument("--verify", type=Path, default=None, help="Verify an existing portable zip instead of building.")
    args = parser.parse_args(argv)

    if args.verify is not None:
        errs = verify_portable_zip(args.verify)
        if errs:
            for e in errs:
                print(f"FAIL: {e}", file=sys.stderr)
            return 1
        print(f"VERIFY OK: {args.verify} ({args.verify.stat().st_size / (1024 * 1024):.1f} MB)")
        return 0

    zip_path, sha_path = build_portable_zip(
        ROOT,
        args.output_dir,
        version=args.version,
        python_dir=args.python_dir,
        cache_dir=args.cache_dir,
    )
    errs = verify_portable_zip(zip_path)
    if errs:
        for e in errs:
            print(f"FAIL: {e}", file=sys.stderr)
        return 1
    size_mb = zip_path.stat().st_size / (1024 * 1024)
    print(f"BUILT OK: {zip_path} ({size_mb:.1f} MB)")
    print(f"CHECKSUM: {sha_path}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
