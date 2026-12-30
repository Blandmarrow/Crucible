# Pending code splits

**Status: living.** A handoff queue, not a topic file: it has no Documentation Map row (listed in `NON_TOPIC_DEV_DOCS` in `scripts/check_docs.py`; preserve that entry on any future `docs-architecture` `--reconfigure`). One entry per oversized or coupled code file that needs a split, naming the seam.

Choosing a clean seam is easiest for the session that just read the file; executing a behavior-preserving split (moving code, fixing imports/monkeypatches, running tests) is safest at the **start** of a fresh session. Record the seam here after an urgent hotfix or retrofit survey, then execute the split **first** before the next feature touches that file. (Unlike doc splits in `pending-splits.md` — append now, split next session — code splits happen *before* feature work and queue here only as a hotfix/retrofit buffer.)

## How entries work

- The `##` heading MUST be the file's exact repo-relative POSIX path (case-sensitive, matching `scripts/check_code_health.py`).
- **Keep entries sorted alphabetically by path** under `## Queue` to prevent merge conflicts across parallel branches.
- **Write proposed new filenames as plain text, never in backticks** (`scripts/check_docs.py` FAILs on inline-code paths that do not exist yet).
- Append ` (structural)` to a heading for an under-cap file that still needs a semantic split (skips the staleness WARN).

```markdown
## backend/services/example_service.py

- **Added:** 2026-01-15 (SLOC: 740, cap: 600)
- **Priority:** next-touch | urgent | deferred
- **Extracts:** `build_report`, `format_csv`, `_score_bucket`
- **Proposed target:** backend/services/example_reporting.py
- **Why this seam:** reporting and CSV formatting share no mutable state with CRUD logic
- **Watch for:** `backend/tests/test_example.py` patches `example_service.now_utc` — keep re-export or update patch target; `routers/export.py` imports `build_report`
- **Test command:** `pytest backend/tests/test_example.py -q`
```

`Watch for` and `Test command` save the next session the most time: record monkeypatch targets, circular-import traps, route/ORM registration order, and Fast Refresh boundaries.

`scripts/check_code_health.py` parses only entries under `## Queue` (ignoring fenced code blocks) and warns in both directions:
- **Missing seam WARN**: a file in `PENDING_SPLITS_SCOPE` (default: non-legacy over-cap files and legacy files using hotfix headroom) has no heading here.
- **Stale entry WARN**: a queued file no longer exists or has shrunk to `<= role_cap * SPLIT_TARGET_FRACTION` (default 75%), unless marked `(structural)`. Delete retired entries in the same PR as the split.

## Queue
