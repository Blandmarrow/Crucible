"""Tests for scripts/build_portable.py (portable Windows release builder)."""
from __future__ import annotations

import json
import sys
import zipfile
from pathlib import Path

import pytest

SCRIPTS_DIR = Path(__file__).resolve().parent.parent.parent / "scripts"
if str(SCRIPTS_DIR) not in sys.path:
    sys.path.insert(0, str(SCRIPTS_DIR))

import build_portable  # noqa: E402


def _make_fake_repo(tmp_path: Path, version: str = "1.6.1") -> tuple[Path, Path]:
    """Create a minimal repo tree + fake standalone python dir for testing."""
    repo = tmp_path / "repo"
    (repo / "backend" / "tests").mkdir(parents=True)
    (repo / "backend" / "__pycache__").mkdir(parents=True)
    (repo / "backend" / ".pytest_cache").mkdir(parents=True)
    (repo / "frontend" / "dist" / "assets").mkdir(parents=True)
    (repo / "frontend" / "public").mkdir(parents=True)
    (repo / "frontend" / "src").mkdir(parents=True)
    (repo / "frontend" / "node_modules" / "pkg").mkdir(parents=True)
    (repo / "scripts").mkdir(parents=True)
    (repo / "docs" / "images" / "icons").mkdir(parents=True)
    (repo / "docs" / "dev").mkdir(parents=True)
    (repo / "extras" / "ComfyUI-CrucibleBridge").mkdir(parents=True)
    (repo / ".git").mkdir(parents=True)
    (repo / "venv" / "Scripts").mkdir(parents=True)
    (repo / "data" / "datasets").mkdir(parents=True)
    (repo / "models").mkdir(parents=True)

    # Required files
    (repo / "Crucible.bat").write_text("@echo off\n", encoding="utf-8")
    (repo / "manage.ps1").write_text("# manage\n", encoding="utf-8")
    (repo / "README.md").write_text("# Crucible\n", encoding="utf-8")
    (repo / "LICENSE").write_text("AGPL-3.0\n", encoding="utf-8")
    (repo / "THIRD_PARTY_NOTICES.md").write_text("Notices\n", encoding="utf-8")
    (repo / ".env.example").write_text("CRUCIBLE_PORT=8000\n", encoding="utf-8")
    (repo / "backend" / "main.py").write_text("app = None\n", encoding="utf-8")
    (repo / "backend" / "alembic.ini").write_text("[alembic]\n", encoding="utf-8")
    (repo / "backend" / "version.py").write_text(f'__version__ = "{version}"\n', encoding="utf-8")
    (repo / "backend" / "requirements.txt").write_text("fastapi>=0.116\n", encoding="utf-8")
    (repo / "frontend" / "dist" / "index.html").write_text("<html></html>\n", encoding="utf-8")
    (repo / "frontend" / "dist" / "assets" / "app.js").write_text("console.log(1);\n", encoding="utf-8")
    (repo / "frontend" / "public" / "favicon.svg").write_text("<svg/>\n", encoding="utf-8")
    (repo / "scripts" / "launcher.ps1").write_text("# launcher\n", encoding="utf-8")
    (repo / "scripts" / "bind_host.py").write_text("# bind\n", encoding="utf-8")
    (repo / "scripts" / "repair_venv.py").write_text("# repair\n", encoding="utf-8")
    (repo / "scripts" / "splash_server.py").write_text("# splash\n", encoding="utf-8")
    (repo / "scripts" / "splash.html").write_text("<html></html>\n", encoding="utf-8")
    (repo / "docs" / "server.md").write_text("# Server\n", encoding="utf-8")
    (repo / "docs" / "images" / "Crucible Logo Animated.html").write_text("<svg/>\n", encoding="utf-8")
    for sz in (16, 32, 256):
        (repo / "docs" / "images" / "icons" / f"crucible-icon-{sz}.png").write_bytes(b"PNG")
    (repo / "docs" / "images" / "icons" / "crucible.ico").write_bytes(b"ICO")
    (repo / "extras" / "ComfyUI-CrucibleBridge" / "__init__.py").write_text("", encoding="utf-8")

    # Forbidden files that MUST NOT leak into the portable zip
    (repo / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")
    (repo / ".env").write_text("HF_TOKEN=secret\n", encoding="utf-8")
    (repo / "dataset_manager.db").write_bytes(b"sqlite")
    (repo / "venv" / "Scripts" / "python.exe").write_bytes(b"exe")
    (repo / "data" / "datasets" / "secret.png").write_bytes(b"img")
    (repo / "models" / "weights.safetensors").write_bytes(b"weights")
    (repo / "frontend" / "src" / "App.tsx").write_text("export default null;\n", encoding="utf-8")
    (repo / "frontend" / "node_modules" / "pkg" / "index.js").write_text("", encoding="utf-8")
    (repo / "backend" / "tests" / "test_x.py").write_text("", encoding="utf-8")
    (repo / "backend" / "__pycache__" / "main.cpython-312.pyc").write_bytes(b"pyc")
    (repo / "backend" / ".pytest_cache" / "README.md").write_text("cache\n", encoding="utf-8")
    (repo / "backend" / "requirements-ci.txt").write_text("pytest\n", encoding="utf-8")
    (repo / "docs" / "dev" / "roadmap.md").write_text("# internal\n", encoding="utf-8")

    fake_py = tmp_path / "standalone_python"
    (fake_py / "Lib").mkdir(parents=True)
    (fake_py / "python.exe").write_bytes(b"MZ-fake-python")
    (fake_py / "Lib" / "os.py").write_text("# stdlib\n", encoding="utf-8")

    return repo, fake_py


def test_build_and_verify_portable_zip(tmp_path: Path) -> None:
    repo, fake_py = _make_fake_repo(tmp_path, version="1.7.0")
    out_dir = tmp_path / "out"

    zip_path, sha_path = build_portable.build_portable_zip(
        repo, out_dir, version="v1.7.0", python_dir=fake_py
    )

    assert zip_path.name == "Crucible-v1.7.0-windows-portable.zip"
    assert sha_path.name == "Crucible-v1.7.0-windows-portable.zip.sha256"
    assert build_portable.verify_portable_zip(zip_path) == []

    # Check SHA-256 sidecar matches actual zip
    recorded = sha_path.read_text(encoding="utf-8").strip().split()[0]
    assert recorded == build_portable.sha256_file(zip_path)

    # Check .portable manifest and absence of forbidden items
    with zipfile.ZipFile(zip_path, "r") as zf:
        names = set(zf.namelist())
        meta = json.loads(zf.read("Crucible/.portable").decode("utf-8"))
        assert meta["version"] == "1.7.0"
        assert meta["python_version"] == build_portable.PYTHON_VERSION
        assert meta["python_tag"] == build_portable.PYTHON_TAG
        assert "Crucible/docs/server.md" in names
        assert "Crucible/docs/images/icons/crucible.ico" in names
        assert "Crucible/extras/ComfyUI-CrucibleBridge/__init__.py" in names
        assert "Crucible/backend/alembic.ini" in names
        assert b"\r\n" in zf.read("Crucible/Crucible.bat")
        assert not any(".git/" in n for n in names)
        assert not any("node_modules" in n for n in names)
        assert not any("frontend/src/" in n for n in names)
        assert not any("docs/dev/" in n for n in names)
        assert not any(".pytest_cache" in n for n in names)
        assert not any(n.endswith(".db") or n.endswith(".env") for n in names)
        assert not any(n.endswith(".pyc") for n in names)


def test_build_rejects_version_mismatch(tmp_path: Path) -> None:
    repo, fake_py = _make_fake_repo(tmp_path, version="1.6.1")
    with pytest.raises(ValueError, match="does not match"):
        build_portable.build_portable_zip(repo, tmp_path / "out", version="v9.9.9", python_dir=fake_py)


def test_build_requires_prebuilt_frontend(tmp_path: Path) -> None:
    repo, fake_py = _make_fake_repo(tmp_path)
    (repo / "frontend" / "dist" / "index.html").unlink()
    with pytest.raises(FileNotFoundError, match="Pre-built frontend not found"):
        build_portable.build_portable_zip(repo, tmp_path / "out", python_dir=fake_py)


def test_verify_catches_tampered_sha256_and_forbidden_file(tmp_path: Path) -> None:
    repo, fake_py = _make_fake_repo(tmp_path)
    zip_path, sha_path = build_portable.build_portable_zip(repo, tmp_path / "out", python_dir=fake_py)

    # Tamper with sidecar checksum
    sha_path.write_text("0" * 64 + f"  {zip_path.name}\n", encoding="utf-8")
    errs = build_portable.verify_portable_zip(zip_path)
    assert any("SHA-256 sidecar mismatch" in e for e in errs)

    # Empty sidecar must report a clean error, never IndexError
    sha_path.write_text("   \n", encoding="utf-8")
    errs_empty = build_portable.verify_portable_zip(zip_path)
    assert any("empty or malformed" in e for e in errs_empty)

    # Inject a forbidden .env and a zip-slip path and verify both are flagged
    sha_path.unlink()
    with zipfile.ZipFile(zip_path, "a") as zf:
        zf.writestr("Crucible/.env", "SECRET=1\n")
        zf.writestr("Crucible/../escape.txt", "bad\n")
    errs2 = build_portable.verify_portable_zip(zip_path)
    assert any("Forbidden file present: Crucible/.env" in e for e in errs2)
    assert any("escapes Crucible/ root" in e for e in errs2)
