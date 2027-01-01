"""Structural guards introduced in Decision 25 Step 4b:

1. **Router-import guard:** `backend/services/`, `backend/workers/`, and `backend/ml/`
   must not acquire new imports of `backend.routers` (including inside functions or
   via relative imports). Pre-existing imports are listed explicitly by `(file, router)`
   pair; an entry no longer used also fails, so the allowlist can only shrink.
2. **Fresh-process isolated import guard:** every module touched by the Step 4b filter
   extraction must import cleanly on its own in a fresh Python interpreter, so no
   circular import can hide behind pytest's load order.
"""
from __future__ import annotations

import ast
import subprocess
import sys
from pathlib import Path

import pytest

REPO_ROOT = Path(__file__).resolve().parent.parent.parent
GUARDED_DIRS = (
    REPO_ROOT / "backend" / "services",
    REPO_ROOT / "backend" / "workers",
    REPO_ROOT / "backend" / "ml",
)

# Pre-existing router imports remaining after Step 4b moved image filters out of
# `backend/routers/images.py`. Listed by `(repo_rel_path, router_module)` so a file
# cannot silently start importing a *different* router, and removing an import forces
# the entry here to be removed too.
ALLOWED_ROUTER_IMPORTS: frozenset[tuple[str, str]] = frozenset({
    ("backend/services/analyst_actions/caption_actions.py", "backend.routers.captioning"),
    ("backend/services/analyst_actions/plan_execution.py", "backend.routers.quality"),
    ("backend/services/analyst_actions/quality_actions.py", "backend.routers.quality"),
    ("backend/services/analyst_actions/recaption_continuation.py", "backend.routers.captioning"),
    ("backend/services/caption_setup.py", "backend.routers.captioning"),
    ("backend/services/job_retry.py", "backend.routers.quality"),
    ("backend/services/label_service.py", "backend.routers.images"),
    ("backend/services/run_service.py", "backend.routers.captioning"),
    ("backend/services/run_service.py", "backend.routers.comfy"),
    ("backend/services/run_service.py", "backend.routers.export"),
    ("backend/services/run_service.py", "backend.routers.quality"),
    ("backend/services/run_service.py", "backend.routers.versioning"),
})


def _router_target(module: str) -> str | None:
    """Normalize a dotted module path to `backend.routers.<name>` (or `backend.routers`)."""
    if module == "backend.routers":
        return "backend.routers"
    if module.startswith("backend.routers."):
        parts = module.split(".")
        return ".".join(parts[:3])
    return None


def _resolve_relative(rel_path: str, level: int, module: str | None) -> str:
    """Resolve a relative `from ... import ...` module path given a repo-relative `.py` path."""
    parts = Path(rel_path).with_suffix("").parts
    # Package parts for `backend/services/foo.py` are `("backend", "services")`;
    # for `backend/services/__init__.py` they are `("backend", "services")`.
    pkg = parts[:-1]
    drop = level - 1
    base = pkg[: len(pkg) - drop] if drop > 0 else pkg
    if module:
        return ".".join((*base, *module.split(".")))
    return ".".join(base)


def _find_router_imports_in_source(rel_path: str, source: str) -> set[tuple[str, str]]:
    """Return every `(rel_path, router_module)` imported anywhere in `source` (including functions)."""
    tree = ast.parse(source, filename=rel_path)
    found: set[tuple[str, str]] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            for alias in node.names:
                target = _router_target(alias.name)
                if target:
                    found.add((rel_path, target))
        elif isinstance(node, ast.ImportFrom):
            mod = _resolve_relative(rel_path, node.level, node.module) if node.level else (node.module or "")
            if mod == "backend.routers":
                for alias in node.names:
                    found.add((rel_path, f"backend.routers.{alias.name}"))
            elif mod == "backend":
                for alias in node.names:
                    if alias.name == "routers":
                        found.add((rel_path, "backend.routers"))
            else:
                target = _router_target(mod)
                if target:
                    found.add((rel_path, target))
    return found


def _scan_repo_router_imports() -> set[tuple[str, str]]:
    found: set[tuple[str, str]] = set()
    for base in GUARDED_DIRS:
        for path in sorted(base.rglob("*.py")):
            rel = path.relative_to(REPO_ROOT).as_posix()
            found |= _find_router_imports_in_source(rel, path.read_text(encoding="utf-8"))
    return found


def _check_router_imports(
    actual: set[tuple[str, str]],
    allowed: frozenset[tuple[str, str]],
) -> tuple[set[tuple[str, str]], set[tuple[str, str]]]:
    """Return `(unexpected, stale)` pairs."""
    return actual - allowed, allowed - actual


def test_no_new_or_stale_router_imports():
    actual = _scan_repo_router_imports()
    unexpected, stale = _check_router_imports(actual, ALLOWED_ROUTER_IMPORTS)
    assert not unexpected, (
        "Services/workers/ml must not add new imports of backend.routers:\n"
        + "\n".join(f"  {f} -> {r}" for f, r in sorted(unexpected))
    )
    assert not stale, (
        "Remove unused entries from ALLOWED_ROUTER_IMPORTS (the allowlist can only shrink):\n"
        + "\n".join(f"  {f} -> {r}" for f, r in sorted(stale))
    )


def test_router_import_guard_catches_seeded_imports_and_stale_allowlist():
    """Self-test: prove every import form (top-level, function-local, bare, relative)
    and an unused allowlist entry each fail the guard."""
    rel = "backend/services/example_service.py"
    samples = [
        "from backend.routers.images import _apply_image_filters\n",
        "def f():\n    from backend.routers import images\n",
        "def f():\n    import backend.routers.images as im\n",
        "def f():\n    from ..routers import images\n",
        "def f():\n    from ..routers.images import SELECT_ALL_ID_CAP\n",
    ]
    for src in samples:
        found = _find_router_imports_in_source(rel, src)
        assert found == {(rel, "backend.routers.images")}, f"Missed seeded import in: {src!r}"
        unexpected, stale = _check_router_imports(found, frozenset())
        assert unexpected == {(rel, "backend.routers.images")}
        assert not stale

    pkg_samples = [
        "from backend import routers\n",
        "def f():\n    from .. import routers\n",
        "def f():\n    from backend import routers as r\n",
    ]
    for src in pkg_samples:
        found = _find_router_imports_in_source(rel, src)
        assert found == {(rel, "backend.routers")}, f"Missed package router import in: {src!r}"
        unexpected, stale = _check_router_imports(found, frozenset())
        assert unexpected == {(rel, "backend.routers")}
        assert not stale

    assert _find_router_imports_in_source(rel, "from backend import models\n") == set()
    assert _find_router_imports_in_source(rel, "from .. import models\n") == set()

    unexpected, stale = _check_router_imports(
        set(), frozenset({(rel, "backend.routers.images")})
    )
    assert not unexpected
    assert stale == {(rel, "backend.routers.images")}


ISOLATED_MODULES = (
    "backend.services.image_filters",
    "backend.services.image_set_service",
    "backend.services.make_set_service",
    "backend.routers.images",
    "backend.routers.labels",
    "backend.services.analyst_actions",
    "backend.services.analyst_actions.contracts",
    "backend.services.analyst_actions.quality_actions",
    "backend.services.analyst_actions.file_actions",
    "backend.services.analyst_actions.caption_actions",
    "backend.services.analyst_actions.vision_actions",
    "backend.services.analyst_actions.label_actions",
    "backend.services.analyst_actions.upscale_actions",
    "backend.services.analyst_actions.threshold_actions",
    "backend.services.analyst_actions.registry",
    "backend.services.analyst_actions.parser",
    "backend.services.analyst_actions.jobs",
    "backend.services.analyst_actions.lifecycle",
    "backend.services.analyst_actions.recaption_continuation",
    "backend.services.analyst_actions.plan_execution",
    "backend.services.analyst_caption_edits",
    "backend.services.analyst_recaption",
    "backend.services.analyst_context",
    "backend.services.analyst_context.contracts",
    "backend.services.analyst_context.tool_rendering",
    "backend.services.analyst_context.dataset_sections",
    "backend.services.analyst_context.activity_sections",
    "backend.services.analyst_context.history",
    "backend.services.analyst_context.builder",
    "backend.services.analyst_tools",
    "backend.services.analyst_tools.contracts",
    "backend.services.analyst_tools.filter_models",
    "backend.services.analyst_tools.filter_resolve",
    "backend.services.analyst_tools.sampling",
    "backend.services.analyst_tools.image_browse",
    "backend.services.analyst_tools.stats",
    "backend.services.analyst_tools.visual_search",
    "backend.services.analyst_tools.near_duplicates",
    "backend.services.analyst_tools.sets",
    "backend.services.analyst_tools.planning",
    "backend.services.analyst_tools.schemas",
    "backend.services.analyst_tools.dispatch",
    "backend.services.analyst_tools.training",
    "backend.services.analyst_tools.training_format",
    "backend.services.analyst_tools.training_hyperparams",
    "backend.services.analyst_tools.training_samples",
    "backend.schemas.training",
    "backend.routers.training",
    "backend.services.training",
    "backend.services.training.aitoolkit_importer",
    "backend.services.training.generic_importer",
    "backend.services.training.importers",
    "backend.services.training.loss_parser",
    "backend.services.training.loss_stats",
    "backend.services.training.memorization",
    "backend.services.training.memorization_matching",
    "backend.services.training.queries",
    "backend.services.training.sample_scoring",
    "backend.services.training.sanitize",
    "backend.services.training.service",
    "backend.services.training.sidecar",
    "backend.services.training.storage",
    "backend.services.training.summary",
    "backend.services.training.sync",
    "backend.services.training.trajectories",
    "backend.services.training.types",
    "backend.services.content_groups_service",
    "backend.services.look_for_service",
    "backend.services.chat_runner",
    "backend.services.chat_runner.state",
    "backend.services.chat_runner.budgets",
    "backend.services.chat_runner.persistence",
    "backend.services.chat_runner.lifecycle",
    "backend.services.chat_runner.execution",
    "backend.services.chat_runner.send",
    "backend.services.chat_runner.plan_wakeup",
    "backend.scripts.bench_scaling",
)


@pytest.mark.parametrize("module_name", ISOLATED_MODULES)
def test_touched_module_imports_cleanly_in_fresh_process(module_name: str):
    """Import each touched module alone in a brand-new interpreter so no circular
    import can hide behind pytest's module load order."""
    proc = subprocess.run(
        [sys.executable, "-c", f"import {module_name}"],
        cwd=str(REPO_ROOT),
        capture_output=True,
        text=True,
        timeout=60,
    )
    assert proc.returncode == 0, (
        f"Importing {module_name} alone failed (exit {proc.returncode}):\n{proc.stderr}"
    )
