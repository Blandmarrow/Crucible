"""Structural guard: every snapshot `source` written in the backend is accepted by
`VersionOut.source` and handled by the frontend (`Version["source"]` and `SOURCE_BADGE`).

Omitting a new snapshot source from `VersionOut.source` (a `Literal`) makes
`GET /datasets/{id}/versions` fail with a 500 `ResponseValidationError` the moment
such a snapshot is created, locking the user out of the Versions page and Restore
(happened twice: `analyst_action` and `reflag`). This guard catches any new or
mismatched `source` in CI before it can land.
"""
from __future__ import annotations

import ast
import inspect
import re
from pathlib import Path
from typing import get_args

from backend.schemas.versioning import VersionOut
from backend.services import version_service

REPO_ROOT = Path(__file__).resolve().parents[2]
BACKEND_DIR = REPO_ROOT / "backend"
FRONTEND_TYPES = REPO_ROOT / "frontend" / "src" / "types" / "versioning.ts"
VERSIONS_PAGE = REPO_ROOT / "frontend" / "src" / "pages" / "VersionsPage.tsx"


def _schema_sources() -> set[str]:
    args = get_args(VersionOut.model_fields["source"].annotation)
    assert args, "VersionOut.source must be a typing.Literal of allowed source strings"
    assert all(isinstance(a, str) for a in args), args
    return set(args)


def _call_name(node: ast.Call) -> str | None:
    if isinstance(node.func, ast.Name):
        return node.func.id
    if isinstance(node.func, ast.Attribute):
        return node.func.attr
    return None


def _backend_written_sources() -> set[str]:
    """Collect every `source` value passed to `create_snapshot` / `DatasetVersion`
    in non-test backend code, plus `create_snapshot`'s default."""
    default_source = inspect.signature(version_service.create_snapshot).parameters["source"].default
    assert isinstance(default_source, str)
    found: set[str] = {default_source}

    for path in sorted(BACKEND_DIR.rglob("*.py")):
        if "tests" in path.relative_to(BACKEND_DIR).parts:
            continue
        tree = ast.parse(path.read_text(encoding="utf-8"), filename=str(path))
        for node in ast.walk(tree):
            if not isinstance(node, ast.Call):
                continue
            name = _call_name(node)
            if name not in {"create_snapshot", "DatasetVersion"}:
                continue
            for kw in node.keywords:
                if kw.arg != "source":
                    continue
                # `create_snapshot` itself forwards its `source` parameter into `DatasetVersion(...)`.
                if (
                    name == "DatasetVersion"
                    and path.name == "version_service.py"
                    and isinstance(kw.value, ast.Name)
                    and kw.value.id == "source"
                ):
                    continue
                assert isinstance(kw.value, ast.Constant) and isinstance(kw.value.value, str), (
                    f"{path.relative_to(REPO_ROOT)}:{node.lineno} passes a non-literal `source` "
                    f"to `{name}`; use a string literal so this guard can verify it against VersionOut.source"
                )
                found.add(kw.value.value)
    return found


def test_every_snapshot_source_is_allowed_by_version_out_schema():
    allowed = _schema_sources()
    written = _backend_written_sources()
    missing_from_schema = written - allowed
    assert not missing_from_schema, (
        f"Snapshot source(s) {sorted(missing_from_schema)} are written by backend code "
        f"but missing from `VersionOut.source` in backend/schemas/versioning.py — "
        f"GET /datasets/{{id}}/versions will 500 on them."
    )
    unused_in_schema = allowed - written
    assert not unused_in_schema, (
        f"`VersionOut.source` lists unused source(s) {sorted(unused_in_schema)} that no "
        f"backend caller writes."
    )


def test_frontend_version_source_types_and_badges_match_schema():
    allowed = _schema_sources()

    types_src = FRONTEND_TYPES.read_text(encoding="utf-8")
    m_iface = re.search(r"export interface Version\s*\{(.*?)\}", types_src, re.S)
    assert m_iface is not None, "Could not locate `export interface Version` in frontend/src/types/versioning.ts"
    m_source = re.search(r"source:\s*([^;]+);", m_iface.group(1))
    assert m_source is not None, "Could not locate `source:` field on `interface Version`"
    ts_sources = set(re.findall(r'"([^"]+)"', m_source.group(1)))
    assert ts_sources == allowed, (
        f"frontend/src/types/versioning.ts Version.source {sorted(ts_sources)} != "
        f"VersionOut.source {sorted(allowed)}"
    )

    page_src = VERSIONS_PAGE.read_text(encoding="utf-8")
    m_badges = re.search(r"const SOURCE_BADGE\b[^=]*=\s*\{(.*?)\n\};", page_src, re.S)
    assert m_badges is not None, "Could not locate `SOURCE_BADGE` in frontend/src/pages/VersionsPage.tsx"
    badge_keys = set(re.findall(r"^\s*([a-z0-9_]+)\s*:", m_badges.group(1), re.M))
    assert badge_keys == allowed, (
        f"frontend/src/pages/VersionsPage.tsx SOURCE_BADGE keys {sorted(badge_keys)} != "
        f"VersionOut.source {sorted(allowed)}"
    )
