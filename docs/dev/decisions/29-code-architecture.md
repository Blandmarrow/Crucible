# Decision 29: Code architecture guardrails

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-30.
- **Status:** **Decided** (2026-12-30, by the user). Amends
  [decision 1](01-documentation-architecture.md) and
  [decision 2](02-claude-md-budget-and-hub-routing.md) (`MAX_CLAUDE_WORDS` budget).
- **Decision:**
  1. Adopt **code-architecture v1.1** in **Retrofit** mode with **Modules A (Split Queue)** and
     **B (Import Boundaries)** enabled, enforced by `scripts/check_code_health.py` (Python 3.9+
     stdlib only) in `.github/workflows/check-code-health.yml`.
  2. Enforce role-based **SLOC** (Source Lines of Code — blank lines, comments, and Python
     PEP 257 docstrings excluded) caps across `backend`, `frontend/src`, `frontend/e2e`, and
     `scripts`: routers/models/schemas `450`, workers `500`, services/ML/UI pages (`.tsx`) `600`,
     UI page helpers (`pages/**/*.ts`)/components/hooks/utils/store/constants/contexts `350`,
     UI api `400`, UI types `500`, standalone scripts `700`, tests (`backend/tests/**/*.py`,
     `frontend/e2e/**/*.{ts,mjs,js}`) `900`, default `500` (`NOTE` at 80%; `CAP_NEARING` hidden
     by default in full-repo output unless `--show-notes` is passed). State the **quality-first
     rule** explicitly in `docs/dev/code-architecture.md`: never drop edge-case handling,
     clarity, or tests to fit under a SLOC cap; split a real independent seam first or request a
     dated `EXEMPT_CAPS` exception.
  3. Freeze existing oversized files (83 files on day one) in `scripts/code-health-baseline.json`
     (flat sorted `{path: int}` JSON). Give **both** healthy files (`CAP_HEADROOM_SLOC = 25`)
     and ratcheted legacy files (`LEGACY_HEADROOM_SLOC = 25`) a fixed, non-compounding **`+25`
     SLOC** urgent-hotfix buffer (`WARN` + split-queue seam required inside buffer; hard `FAIL`
     above it; `EXEMPT_CAPS` has zero headroom). Set the shrink warning threshold to a flat `25`
     SLOC (`SHRINK_WARN_DELTA_SLOC = 25`, `SHRINK_WARN_FRACTION = 0.0`). Ceilings only move down
     via `--update-baseline --write`. Only the human user may raise caps, add `EXEMPT_CAPS`,
     apply `allow-baseline-increase`, or re-initialize the baseline.
  4. Enforce monotonic baselines and shrink tightening in CI (`.github/workflows/check-code-health.yml`):
     run `--fail-on-shrink` (upgrading `LEGACY_SHRUNK` and `LEGACY_GRADUATED` to `FAIL`) and, on
     pull requests without the `allow-baseline-increase` label, `--check-baseline-diff <base-sha>`
     (FAILing with `BASELINE_RAISED` on added keys or raised ceilings). Always print
     `NOTE HEADER_SKIPPED` for files skipped by `SKIP_GENERATED_HEADER`.
  5. Exempt `backend/alembic/**`, `scripts/check_docs.py`, and `scripts/check_code_health.py`
     in `EXEMPT_GLOBS`; add `frontend/src/index.css` to `EXEMPT_CAPS` (`cap: 1400`, review
     `2027-06-30`); keep only `frontend/e2e/helpers.ts` in `SUSPICIOUS_NAME_ALLOWLIST` (dropping
     the dead `backend/utils.py` entry, since `utils` is not a flagged junk stem). Document
     unscanned blind spots (`scripts/launcher.ps1`, `manage.ps1`, `manage.sh`, `Crucible.bat`,
     `Crucible-Box.bat` — unsupported `.ps1`/`.bat` extensions and root-level files outside
     `SOURCE_ROOTS`).
  6. Keep 3 non-duplicated `IMPORT_RULES` in `scripts/check_code_health.py`
     (`prod-no-tests-or-scripts` covering `backend/*.py` + subdirs, `models-no-routers-or-services`,
     and `frontend-utils-api-no-ui` covering `{utils,api,constants}/**/*.{ts,tsx}` across static,
     bare, dynamic `import()`, and `require()`). Leave `services/`/`ml/`/`workers/` →
     `backend/routers/` isolation solely to `backend/tests/test_router_import_guard.py` (exact
     `(file, router)` pair allowlist + `ISOLATED_MODULES` guard) so router-import allowlists
     have one single source of truth.
  7. Keep `docs/dev/pending-code-splits.md` under `PENDING_SPLITS_SCOPE = "hotfix_or_over_cap"`,
     merge `"pending-code-splits.md"` into `NON_TOPIC_DEV_DOCS` in `scripts/check_docs.py`, and
     seed the queue for the pre-M14 split PRs (`frontend/src/types/index.ts`,
     `backend/services/analyst_tools.py`, `frontend/src/pages/GalleryPage.tsx`) plus
     `backend/services/analyst_actions.py` and `backend/services/chat_runner.py`. Make all 9
     backend structural guard tests (`test_scores_stale.py`, `test_gpu_executor_guard.py`,
     `test_ml_image_opens.py`, `test_prefetch_halves.py`, `test_caption_match.py`,
     `test_sql_prefix_guard.py`, `test_video_probe.py`, `test_similarity_scorer.py`,
     `test_analyst_context.py`) subpackage-safe with nested-package regression tests so upcoming
     package splits cannot silently bypass guards. Raise `MAX_CLAUDE_WORDS` and
     `NOTE_CLAUDE_WORDS` from `6700` to `6850` for the ~89-word `CLAUDE.md` stub, Map row, and
     Verification gate row (leaving `AGENTS.md` untouched as a thin shim).
  8. Defer **Module C** (native Ruff/ESLint complexity rules — respecting `ruff.toml`'s narrow
     `E9`/`F` scope and ESLint's existing react-hooks backlog) and **Module D** (tracked
     `.githooks/pre-commit`).
- **Rationale:**
  - Several core modules (`analyst_actions.py`, `analyst_plan_service.py`, `analyst_tools.py`,
    `GalleryPage.tsx`, `ImageDetailPage.tsx`, `comfy.py`) grew past 2,300–3,700 SLOC through
    incremental additions. Freezing legacy debt while capping all new and healthy files stops
    further sprawl immediately without forcing a disruptive rewrite week.
  - Measuring SLOC instead of raw lines prevents punishing docstrings and comments (e.g.
    `backend/utils.py` is 1,524 raw lines but 649 SLOC due to invariant docstrings mandated by
    `docs-architecture`).
  - Giving healthy files the same `+25` SLOC urgent-hotfix buffer avoids forcing premature
    splits mid-incident, while `--fail-on-shrink` and `--check-baseline-diff` prevent silent
    baseline creep or forgotten ratchets in CI.
  - Keeping router-import isolation in `backend/tests/test_router_import_guard.py` avoids two
    diverging allowlists and preserves exact `(file, router)` pair enforcement and `FAIL` on
    stale entries.
- **Rejected alternatives:**
  - **Raw line caps:** penalizes `docs-architecture` docstrings and encourages stripping comments
    or golfing code.
  - **Prose-only guidance in `CLAUDE.md` / `AGENTS.md` without a CI ratchet:** loses to local
    gravity whenever an agent appends to an already-open large file.
  - **Duplicating router-import rules in `check_code_health.py`:** creates dual-allowlist drift
    against `backend/tests/test_router_import_guard.py`.
  - **Enabling Ruff complexity / style rules immediately (Module C):** conflicts with
    `ruff.toml`'s deliberate no-formatter scope and creates unrelated churn before legacy splits.
- **How it's verified:** `python scripts/check_code_health.py --self-test`,
  `python scripts/check_code_health.py --fail-on-shrink`,
  `python scripts/check_code_health.py --check-baseline-diff main`,
  `pytest` over all 9 updated structural guard tests + `test_router_import_guard.py`, and
  `python scripts/check_docs.py --self-test` + `python scripts/check_docs.py` confirming zero
  regressions across both checkers.
