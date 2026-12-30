# Decision 29: Code architecture guardrails

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-30.
- **Status:** **Decided** (2026-12-30, by the user). Amends
  [decision 1](01-documentation-architecture.md) and
  [decision 2](02-claude-md-budget-and-hub-routing.md) (`MAX_CLAUDE_WORDS` budget).
- **Decision:**
  1. Adopt **code-architecture v1.0** in **Retrofit** mode with **Modules A (Split Queue)** and
     **B (Import Boundaries)** enabled, enforced by `scripts/check_code_health.py` (Python 3.9+
     stdlib only) in `.github/workflows/check-code-health.yml`.
  2. Enforce role-based **SLOC** (Source Lines of Code — blank lines, comments, and Python
     PEP 257 docstrings excluded) caps across `backend`, `frontend/src`, `frontend/e2e`, and
     `scripts`: routers/models/schemas `450`, workers `500`, services/ML/UI pages `600`,
     UI components/hooks/utils/store `350`, UI api/constants `400`, standalone scripts `700`,
     tests `900`, default `500` (`NOTE` at 80%).
  3. Freeze existing oversized files (83 files on day one) in `scripts/code-health-baseline.json`
     (flat sorted `{path: int}` JSON) with a fixed non-compounding **`+25` SLOC** urgent-hotfix
     buffer (`WARN` inside buffer, `FAIL` above it). Ceilings only move down via
     `--update-baseline --write`. Only the human user may raise caps, add `EXEMPT_CAPS`, or
     re-initialize the baseline.
  4. Exempt `backend/alembic/**`, `scripts/check_docs.py`, and `scripts/check_code_health.py`
     in `EXEMPT_GLOBS`; add `frontend/src/index.css` to `EXEMPT_CAPS` (`cap: 1400`, review
     `2027-06-30`); allowlist `backend/utils.py` and `frontend/e2e/helpers.ts` in
     `SUSPICIOUS_NAME_ALLOWLIST`.
  5. Enforce 6 architectural `IMPORT_RULES` (`prod-no-tests-or-scripts`,
     `models-no-routers-or-services`, `ml-no-routers`, `workers-no-routers`,
     `frontend-utils-api-no-ui`, and `services-no-routers` with exact legacy per-file hit-count
     allowlists across 5 existing services so zero new router imports can enter `backend/services/`).
  6. Keep `docs/dev/pending-code-splits.md` under `PENDING_SPLITS_SCOPE = "hotfix_or_over_cap"`
     and merge `"pending-code-splits.md"` into `NON_TOPIC_DEV_DOCS` in `scripts/check_docs.py`.
     Raise `MAX_CLAUDE_WORDS` and `NOTE_CLAUDE_WORDS` from `6700` to `6850` to fit the ~89-word
     `## Code architecture` stub, Documentation Map row, and Verification gate row in `CLAUDE.md`
     (leaving `AGENTS.md` untouched as a thin shim).
  7. Defer **Module C** (native Ruff/ESLint complexity rules — respecting `ruff.toml`'s narrow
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
  - Exact hit-count allowlists on `services-no-routers` block new reverse dependencies today
    while letting legacy imports burn down incrementally.
- **Rejected alternatives:**
  - **Raw line caps:** penalizes `docs-architecture` docstrings and encourages stripping comments
    or golfing code.
  - **Prose-only guidance in `CLAUDE.md` / `AGENTS.md` without a CI ratchet:** loses to local
    gravity whenever an agent appends to an already-open large file.
  - **Enabling Ruff complexity / style rules immediately (Module C):** conflicts with
    `ruff.toml`'s deliberate no-formatter scope and creates unrelated churn before legacy splits.
- **How it's verified:** `python scripts/check_code_health.py --self-test`,
  `python scripts/check_code_health.py`, deliberate bad-input FAIL checks (oversized file,
  forbidden import, ratcheted file exceeding `+25` headroom), and `python scripts/check_docs.py`
  confirming zero regressions across both checkers.
