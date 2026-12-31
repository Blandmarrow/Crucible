# Code architecture & modularity

**Status: living.** Layer boundaries, SLOC role caps, split-vs-exempt criteria, and safe-splitting playbooks for Crucible. Set up with code-architecture v1.1 (see [decisions.md](decisions.md#29-code-architecture-guardrails)). Live caps, exemptions, and import rules live in `scripts/check_code_health.py` (single source of truth).

## Layer map & role caps

Dependencies flow downward only. Never introduce reverse imports or cross-layer shortcuts. (Legacy routers still contain direct DB queries and inline job closures as documented in `CLAUDE.md`; **new** features keep routers thin and place business logic and job bodies in `services/`.) Composition roots (`backend/main.py`, `frontend/src/main.tsx`, `frontend/src/App.tsx`) wire layers together; shared backend root modules (`backend/utils.py`, `backend/config.py`, `backend/database.py`, `backend/media_types.py`, `backend/licenses.py`, `backend/downloads.py`) sit at the base.

| Layer | Directory / glob | Owns | May import from | Must NOT import |
|---|---|---|---|---|
| HTTP Routers | `backend/routers/` | Request parsing, auth/guards, response mapping, job enqueueing | `services/`, `schemas/`, `models/`, `ml/`, `workers/`, shared root modules | `backend/tests/`, `scripts/` |
| Services / Domain | `backend/services/` | Business logic, workflows, batch jobs, orchestration | `models/`, `schemas/`, `ml/`, `workers/`, sibling services (acyclic), shared root modules | `backend/routers/` *(enforced by `backend/tests/test_router_import_guard.py` — 8 legacy files allowlisted by exact `(file, router)` pair; zero new ones)*, `backend/tests/`, `scripts/` |
| ML Modules | `backend/ml/` | GPU/CPU model loaders, scorers, captioners, detectors | `backend/ml/` helpers, shared root modules (`config`, `utils`, `media_types`, `downloads`), narrow existing hooks in `services/` & `workers/` (GPU leases, cancel checks) | `backend/routers/` *(`test_router_import_guard.py`)*, `backend/tests/`, `scripts/` |
| Workers | `backend/workers/` | Job queue and SSE progress broadcaster | `database`, `config`, `models/`, narrow post-job settlement hooks in `services/` (`job_queue.py`) | `backend/routers/` *(`test_router_import_guard.py`)*, `backend/tests/`, `scripts/` |
| Models | `backend/models/` | SQLAlchemy ORM tables and column constraints | stdlib, SQLAlchemy, `database`, sibling models *(existing leaf exceptions: `models/image.py` → `utils`, `models/detection.py` → `ml`)* | `routers/`, `services/`, `tests/`, `scripts/` |
| Schemas | `backend/schemas/` | Pydantic API request/response contracts | stdlib, Pydantic, sibling schemas, `models/` constants, `licenses`, `utils`, narrow shared constants/helpers in `services/` | `routers/`, `tests/`, `scripts/` |
| UI Pages | `frontend/src/pages/` | Route composition, pane wiring, top-level page state | `components/`, `hooks/`, `contexts/`, `store/`, `api/`, `utils/`, `constants/`, `types/` | other pages' internals *(sole intentional exception: `pages/lazyPages.ts`, `docs/dev/panes-routing.md`)* |
| UI Components, Hooks & Store | `frontend/src/{components,hooks,store}/` | Reusable UI regions, custom hooks, Zustand stores | `store/`, `contexts/`, `api/`, `utils/`, `constants/`, `types/`, sibling components/hooks *(existing exception: `hooks/useSelectionBarChoice.ts` → `components/`)* | `pages/` *(sole intentional exception: `frontend/src/components/pane/PageRenderer.tsx` → `pages/lazyPages.ts`, `docs/dev/panes-routing.md`)* |
| UI Contexts | `frontend/src/contexts/` | React context providers (`PaneContext.tsx`) | React, `types/`, `utils/`, `constants/`, `store/` | `pages/`, `components/` |
| UI API, Utils & Constants | `frontend/src/{api,utils,constants}/` | Typed HTTP clients, pure transforms, storage/query keys | `types/`, `constants/`, `utils/`, `api/`, narrow hooks in `store/` & `contexts/` (`jobReconcile.ts`, `docsCatalog.ts`, `paneRoute.ts`) | `pages/`, `components/` |
| UI Types | `frontend/src/types/` | Shared TypeScript domain interfaces and union types | sibling type modules only | runtime UI/API/store modules |

### SLOC role caps

**Quality first:** Never drop edge-case handling, clarity, or tests to fit under a SLOC cap. If a clean change does not fit, split a real independent seam first — or ask the user for a dated `EXEMPT_CAPS` exception.

Caps measure **SLOC (Source Lines of Code)** — blank lines, comments, and Python PEP 257 docstrings are excluded so clarity and documentation are never penalized.

| Role | Exact `ROLE_CAPS` glob(s) | SLOC cap | NOTE at | Rationale |
|---|---|---:|---:|---|
| Default | *(root `backend/*.py`, `frontend/src/{App,main}.tsx`, other checked files)* | 500 | 80% | Fits cleanly in one focused review pass |
| Routers / Models / Schemas | `backend/{routers,models,schemas}/**/*.py` | 450 | 80% | Thin HTTP edge and focused data contracts |
| Workers | `backend/workers/**/*.py` | 500 | 80% | Focused queue and progress plumbing |
| Services / ML / UI Pages (TSX) | `backend/{services,ml}/**/*.py`, `frontend/src/pages/**/*.tsx` | 600 | 80% | Cohesive workflows, inference wrappers, or page orchestration |
| UI Page Helpers / Components / Hooks / Utils / Store / Constants / Contexts | `frontend/src/pages/**/*.ts`, `frontend/src/{components,hooks,utils,store,constants,contexts}/**/*.{ts,tsx}` | 350 | 80% | Focused, composable building blocks and pure modules |
| UI API | `frontend/src/api/**/*.{ts,tsx}` | 400 | 80% | Typed endpoint wrappers |
| UI Types | `frontend/src/types/**/*.ts` | 500 | 80% | Shared domain interface catalogs |
| Scripts | `backend/scripts/**/*.py`, `scripts/**/*.py` | 700 | 80% | Standalone CLI and maintenance tools |
| Tests | `backend/tests/**/*.py`, `frontend/e2e/**/*.{ts,mjs,js}` | 900 | 80% | Related test cases stay readable together |

- **`EXEMPT_GLOBS` & generated headers**: Alembic migrations (`backend/alembic/**`), single-file skill checkers (`scripts/check_docs.py`, `scripts/check_code_health.py`), type stubs (`*.d.ts`, `*.pyi`), minified assets (`*.min.js`), and vendored code. Files carrying an explicit generator marker (`@generated`, `Code generated by`, `auto-generated`, `automatically generated`, or `DO NOT EDIT` paired with `generated` — never a bare `"Do not edit..."` comment) in their top 5 lines are skipped (`SKIP_GENERATED_HEADER = True`) and always reported via `NOTE HEADER_SKIPPED` (never silently hidden).
- **`EXEMPT_CAPS`**: Intentionally long, indivisible cohesive files (or rare user-approved temporary bumps). Currently holds `frontend/src/index.css` (cap 1400, review `2027-06-30`: single global theme and design-token stylesheet). Each entry requires `cap`, `reason`, `date`, and `review_after`, and is a hard `FAIL` with zero hotfix headroom.
- **Fixed `+25` SLOC hotfix headroom**: Both healthy files (`CAP_HEADROOM_SLOC = 25`) and ratcheted legacy files (`LEGACY_HEADROOM_SLOC = 25`) get a fixed, non-compounding `+25` SLOC buffer for urgent bugfixes (`WARN CAP_HOTFIX_HEADROOM` / `LEGACY_HOTFIX_HEADROOM` plus `SPLIT_SEAM_MISSING` in `(cap, cap+25]`; hard `FAIL` above `cap+25`).
- **Legacy baseline (`scripts/code-health-baseline.json`)**: Flat sorted `{path: int}` ratchet ceilings for pre-existing oversized files (zero metadata for clean merges). Ceilings only move **down** via `python scripts/check_code_health.py --update-baseline --write` (flat `25` SLOC shrink threshold: `SHRINK_WARN_DELTA_SLOC = 25`, `SHRINK_WARN_FRACTION = 0.0`). CI (`.github/workflows/check-code-health.yml`, triggered on `opened`/`synchronize`/`reopened`/`labeled`/`unlabeled`) enforces `--fail-on-shrink` (upgrading `LEGACY_SHRUNK`, `LEGACY_GRADUATED`, and `LEGACY_MISSING` for deleted baselined files to `FAIL`, and failing `BASELINE_INLINE_FORBIDDEN` if inline `LEGACY_CEILINGS` is non-empty) and, on pull requests, `--check-baseline-diff <base-sha> --strict-new-baseline` (allowing pure git-detected renames via `NOTE [BASELINE_RENAMED]` when the ceiling does not increase, and FAILing with `BASELINE_RAISED` on added keys or raised ceilings unless the PR carries the human-applied `allow-baseline-increase` label).
- **Human-only governance**: **Only the human user** may raise caps, add `EXEMPT_CAPS`, apply `allow-baseline-increase`, or re-initialize a baseline (`--init-baseline --write` refuses to overwrite an existing baseline). Agents may only tighten ceilings.
- **Unscanned blind spots & lexer safety**: `extras/`, `frontend/*.config.{ts,js}`, `scripts/launcher.ps1`, `manage.ps1`, `manage.sh`, `Crucible.bat`, and `Crucible-Box.bat` are **not** scanned by `check_code_health.py` (`.ps1` and `.bat` are not in `LANG_BY_EXT`, and those paths sit outside `SOURCE_ROOTS`). Keep them modular by review discipline. `dist`/`build`/`target` are pruned only at known roots (`ROOT_PRUNE_PATHS`), UTF-16 BOM files are decoded rather than skipped, unreadable source files emit `FAIL [UNREADABLE_SOURCE]`, and source files ending inside an unterminated block comment or string emit `FAIL [LEXER_UNTERMINATED]`.
- **Import boundaries**: `scripts/check_code_health.py` enforces 3 `IMPORT_RULES` (`prod-no-tests-or-scripts` covering `backend/*.py` and subdirs, `models-no-routers-or-services`, and `frontend-utils-api-no-ui` covering `{utils,api,constants}/**/*.{ts,tsx}` across static, bare, barrel (`'../components'`, `'../pages'`), dynamic `import()`, and `require()`). Router-import isolation for `services/`, `ml/`, and `workers/` is enforced solely by `backend/tests/test_router_import_guard.py` (exact `(file, router)` pair allowlist + `ISOLATED_MODULES` guard — intentionally not duplicated in `check_code_health.py`). If a legitimate construct trips a rule, refine the rule — never weaken the boundary.
- **Crucible path-scoped guards to grep on splits**:
  - **9 subpackage-safe backend AST/source guards** (all `rglob`-safe with nested-subpackage self-tests): `backend/tests/test_scores_stale.py`, `backend/tests/test_gpu_executor_guard.py`, `backend/tests/test_ml_image_opens.py`, `backend/tests/test_prefetch_halves.py`, `backend/tests/test_caption_match.py`, `backend/tests/test_sql_prefix_guard.py`, `backend/tests/test_video_probe.py`, `backend/tests/test_similarity_scorer.py`, and `backend/tests/test_analyst_context.py`.
  - **Exact-path backend structural guards**: `backend/tests/test_router_import_guard.py`, `backend/tests/test_clip_build_guard.py`, and `backend/tests/test_version_sources.py` (pins `version_service.py`, `frontend/src/types/versioning.ts`, and `frontend/src/pages/VersionsPage.tsx`).
  - **`inspect.getsource()` guards** (fail loudly if a function body delegates to an extracted helper): `backend/tests/test_video_lineage_mirrors.py`, `backend/tests/test_labels_survive_rebuild_paths.py`, `backend/tests/test_attributes_survive_rebuild_paths.py`, `backend/tests/test_detections_snapshot.py`, and `backend/tests/test_caption_match_snapshot.py`.
  - **Frontend config & cross-stack literal paths**: `frontend/eslint.config.js` (`src/utils/clipboard.ts` override, PM-024), and **grep `backend/tests/` for literal `frontend/src/` paths** before splitting or moving frontend files — 10 backend tests read exact `frontend/src/` paths (notably `backend/tests/test_version_sources.py` on `frontend/src/types/versioning.ts` and `frontend/src/pages/VersionsPage.tsx`, plus `test_analyst_context.py`, `test_caption_setup.py`, `test_captioning_model_registry.py`, `test_image_sort_fields.py`, `test_jobs_list_filters_http.py`, `test_previous_caption.py`, `test_provenance.py`, `test_similarity_scorer.py`, and `test_stats_click_through_edges.py`).

## When to split vs. exempt: Independence vs. Cohesion

Before splitting a file or proposing an exemption, apply this two-axis test:

1. **Independence test (pro-split)** — YES to all four:
   - Does the file hold **2+ distinct responsibilities** with different reasons to change, callers, or test setups?
   - Can every extracted module take a **concrete domain noun** (no `and`, `_part2`, `helpers`, `misc`, or `common`)?
   - Will each resulting file be substantial (**~80–120+ SLOC** or a genuinely shared leaf/contract module), avoiding tiny single-caller micro-files?
   - Is the seam **narrow and acyclic** (no mutual imports and no 6+ parent-private state parameters)?
2. **Cohesion test (pro-`EXEMPT_CAPS`)** — YES if:
   - The file is **one indivisible unit** — a declarative schema/ORM catalog, state-machine transition table, parser dispatch table, tightly coupled algorithm, or code sharing **lock-ordering or transactional boundaries** where splitting would scatter invariants and worsen locality of reasoning.

| Situation | Action |
|---|---|
| Over/near cap AND passes Independence test | **Split first** before feature code (or log seam in `docs/dev/pending-code-splits.md` during an urgent hotfix). |
| Over cap, fails Independence, passes Cohesion | Propose a dated **`EXEMPT_CAPS`** entry (`cap`, `reason`, `date`, `review_after`) for **user approval**. |
| Under cap (or <60% of cap) | **Do not split prematurely.** Wait until a genuine second responsibility emerges. |

## Safe-splitting playbook

### Universal protocol (every stack)

1. **Verify tests first.** Run the target module's test suite and record baseline counts. Add a characterization test if the seam lacks coverage.
2. **Extract leaf dependencies first.** Move shared types, DTOs, constants, and error classes into a **leaf module** with zero upward imports. Prefer **flat 1-level subpackages** over deep nested folder trees.
3. **Land an atomic, behavior-preserving split commit.** Move code verbatim: **no bugfixes, no new features, no logic rewrites, no public renames** in the split commit. Run tests, typechecks, and `python scripts/check_code_health.py` and quote results in the commit body.
4. **Land the feature or fix in the next commit** inside the smaller owning module.
5. **Update references & path-scoped guards.** Grep docs, lint configs (e.g. `eslint.config.*`, `ruff.toml`, `pyproject.toml`), and structural tests for moved filenames.
   - Retire or update any matching entry in `docs/dev/pending-code-splits.md`.
   - Run `python scripts/check_docs.py` so moved inline-code paths never break docs CI.

### Python: package facade, monkeypatch & framework safety

1. **Flat package + thin `__init__.py` facade**:
   - Split a large module into a 1-level package with a leaf `_types.py`/`constants.py`, domain-named submodules, and a thin `__init__.py` re-exporting public symbols via `__all__` so existing callers remain untouched.
2. **Monkeypatch & `mock.patch` safety**:
   - Grep tests for `monkeypatch.setattr` and `patch(` referencing the original module *before* splitting.
   - Moving a caller into a submodule with `from .other import helper` binds a local reference that **ignores** patches on the parent facade. Either update test patch targets to the defining/calling submodule in the split commit (and prove the test still catches breakage), or look up patched collaborators through the package namespace / parameter injection.
3. **Cycles & import-time side effects**:
   - Verify every new submodule imports cleanly in isolation in a fresh interpreter: `python -c "import <pkg>.<submod>"`.
   - Audit top-level import-time side effects (`os.environ.setdefault`, registry hooks, signal handlers) so splitting never changes execution order or runs them twice.
4. **FastAPI & ORM registration order**:
   - In FastAPI routers, preserve route registration order — **static path segments** (`/batch/...`) must stay registered before **parameterized segments** (`/{id}`), and preserve router-level `prefix` and `dependencies`.
   - Keep SQLAlchemy/ORM models eagerly imported from `__init__.py` (or the metadata entrypoint) and run your migration-drift check (`python scripts/check_migrations.py`) immediately after splitting models.
5. **Structural guard tests & subpackages**:
   - Write AST/source guard tests with `rglob("*.py")` (never flat `glob("*.py")`) and key findings by `.relative_to(...).as_posix()` (never bare `p.stem` or `p.name`, which collide across `<pkg>/__init__.py` submodules). When inspecting a module via `__file__`, walk `mod_path.parent.rglob("*.py")` if it is a package `__init__.py`, and add a nested-subpackage regression test (PM-028).

### TypeScript / React: hooks, subcomponents & bundler safety

1. **Decompose bloated pages by role**:
   - **Leaf `.ts` files** (types, constants, query keys, pure transforms — zero React imports).
   - **Custom hooks** (data fetching, mutations, derived state, keyboard/URL sync).
   - **Presentational subcomponents** (cohesive UI regions with narrow typed props), keeping the page file as a thin layout coordinator.
2. **Keep coupled lifecycle hooks together**:
   - Do **not** split mutually dependent `useState`/`useEffect` chains (e.g. mount guards, debounced persistence, focus sync — PM-012) across separate files; keep coupled state transitions in one hook so ordering bugs stay visible.
3. **React Fast Refresh (`react-refresh/only-export-components`)**:
   - Never mix React component exports and non-component runtime exports (constants, helpers, context objects) in the same `.tsx` file. Move non-component exports to a `.ts` leaf file.
4. **Avoid intra-feature barrel imports**:
   - Sibling modules inside a feature folder must import each other directly, **never** through a parent barrel `index.ts` (prevents circular TDZ `ReferenceError` and tree-shaking breaks).
5. **Prop-drilling check**:
   - If splitting requires threading 10+ callbacks through multiple layers, pass one typed controller/actions object from the hook or leave the region unified.

## Anti-patterns (never do these)

1. **`_part2` / `_ext` / `_more` / `Part2` / `Ext` / `Cont` splits (or C# `partial` god classes)**: Line-count slicing doubles navigation cost while keeping the exact same coupling. (`check_code_health.py` warns on these continuation suffixes.)
2. **Junk-drawer modules (`helpers`, `misc`, `common`, `utils2`, `*Helpers`, `*Misc`)**: Unrelated functions dumped in one bucket become circular-import magnets. (`check_code_health.py` warns on generic junk stems and suffixes outside `SUSPICIOUS_NAME_ALLOWLIST`.)
3. **Premature micro-files (<80 SLOC) & wrapper soup**: Extracting tiny single-caller blocks multiplies tool calls and shatters locality of reasoning.
4. **Metric gaming, syntax compression & quality cuts**: Never drop edge-case handling, clarity, or tests to fit under a cap; never join statements with `;`, collapse readable code onto dense one-liners, remove blank lines, or strip docstrings/comments/types.
5. **Mixing structural splits into feature PRs**: Combining large moves with behavior edits makes diffs unreviewable and hides bugs. Split first in an atomic commit.
6. **Silent cap or baseline inflation**: Raising caps, adding exemptions, or resetting baselines without explicit human approval.

## Handling urgent hotfixes & legacy ratchets

- **Small urgent bugfix (within `+25` SLOC fixed headroom — healthy or legacy file)**: Make the minimal surgical fix without refactoring, and record the seam in `docs/dev/pending-code-splits.md` (`WARN CAP_HOTFIX_HEADROOM` or `LEGACY_HOTFIX_HEADROOM`). The headroom does not compound — it is a one-time emergency buffer, not license for creep.
- **Urgent fix needing >25 SLOC in a legacy file (Strangler Fig rule)**: Do **not** launch a 1,500-line refactor mid-incident and do **not** raise the baseline. Put the new fix logic in a clean sibling module and call it from the legacy file via a minimal 2–3 line hook.
- **Feature work in a near-cap or legacy file**: Split **first** — carve out the cohesive slice you are modifying, run `python scripts/check_code_health.py --update-baseline --write` to lock in the lower ceiling, then land the feature in the new module.
- **Ratcheting down (CI-enforced)**: Whenever a legacy file shrinks by `>= 25` SLOC (`SHRINK_WARN_DELTA_SLOC = 25`, `SHRINK_WARN_FRACTION = 0.0`) or drops `<= role_cap`, run `--update-baseline --write` in the same PR. CI runs `--fail-on-shrink` so un-tightened `LEGACY_SHRUNK` and `LEGACY_GRADUATED` findings block merge, and `--check-baseline-diff <base-sha>` blocks unapproved baseline increases.

### Interop with `docs-architecture`

- **Doc splits vs. code splits:** `pending-splits.md` (docs) is *append now, split next session*; `pending-code-splits.md` (code) is *split before features, buffer only for urgent hotfixes*.
- **`NON_TOPIC_DEV_DOCS` preservation:** `pending-code-splits.md` must stay listed in `NON_TOPIC_DEV_DOCS` inside `scripts/check_docs.py`. If you ever run `docs-architecture`'s `scaffold.py --reconfigure`, re-verify `"pending-code-splits.md"` was not overwritten.

## Running checks & interpreting output

```bash
python scripts/check_code_health.py                             # full scan (CAP_NEARING hidden)
python scripts/check_code_health.py --show-notes                # list all CAP_NEARING notes
python scripts/check_code_health.py --fail-on-shrink            # CI mode: fail un-tightened shrinks
python scripts/check_code_health.py --check-baseline-diff main  # fail if baseline raised vs ref
python scripts/check_code_health.py --files a.py b.ts           # scoped check (missing -> FAIL)
python scripts/check_code_health.py --self-test                 # prove clean pass + seeded fails
python scripts/check_code_health.py --update-baseline --write   # monotonic tighten only
```

- **FAIL (exit 1)**: Healthy file past `role_cap + 25`, `EXEMPT_CAPS` violation (no headroom), legacy file past `ceiling + 25`, `IMPORT_RULES` violation, un-tightened shrink under `--fail-on-shrink`, `BASELINE_RAISED` under `--check-baseline-diff`, or nonexistent/out-of-root path passed to `--files` (`FILE_NOT_FOUND`; existing non-source/exempt files in `--files` are silently skipped). Fix before finishing.
- **WARN (exit 0)**: Advisory — e.g. healthy or legacy file inside `+25` hotfix headroom (`CAP_HOTFIX_HEADROOM` / `LEGACY_HOTFIX_HEADROOM`), `LEGACY_SHRUNK`/`LEGACY_GRADUATED` locally without `--fail-on-shrink`, suspicious split/junk-drawer name, zero-match rule/missing baseline path, or missing/stale `docs/dev/pending-code-splits.md` entry. Act on WARNs in files you touch.
- **NOTE (exit 0)**: Informational. `CAP_NEARING` (≥80% of cap) is collapsed to a hidden-count summary in full-repo output — pass `--show-notes` to inspect, and never split solely on a NOTE. Actionable notes (`HEADER_SKIPPED` for generated-header skips, `LONG_LINE`) are always displayed.
