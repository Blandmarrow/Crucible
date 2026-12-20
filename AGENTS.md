# Crucible — Agent Instructions

`CLAUDE.md` at the repository root is Crucible's single source of truth for commands,
verification gates, architecture, key invariants, and the `docs/dev/` Documentation Map.
Keep all project documentation there and in `docs/dev/`—do not duplicate it here.

## How to load project context

`CLAUDE.md` is large enough to exceed some tools' auto-load rule caps (for example,
24 KB in Antigravity). Read the sections you need on demand before planning, editing,
or reviewing:

- **`## Working here`**, **`## Commands`**, and **`## Verification`** — local setup,
  test suites, typecheck/build gates, and drift checks.
- **`## Architecture`** (including **`### Key invariants`**) — data flow and rules
  every change must preserve.
- **`## Documentation Map`** — load only the `docs/dev/` topic file(s) for the
  subsystem your task touches; never read all of `docs/dev/` up front.
- **`### Code review & bug investigation`** — always read `docs/dev/postmortems.md`
  first when reviewing code or investigating a bug.
- **`## Maintaining this documentation`** — invoke the `doc-maintenance` skill before
  editing docs, never write `@docs/...` or `@CLAUDE` outside inline code, and run
  `python scripts/check_docs.py` after any doc change.

## Project skills

Shared repository skills live in `.claude/skills/` (registered for Antigravity via
`.agents/skills.json`). Check and follow a skill's `SKILL.md` whenever your task
matches its scope.

## Windows PowerShell 5.1 note

`CLAUDE.md` shows bash examples (`source venv/bin/activate && ...`). If your shell is
Windows PowerShell 5.1 (no `&&` chaining), invoke the repo venv directly
(`.\venv\Scripts\python.exe ...`), separate chained commands with `;`, and run frontend
checks from `frontend/` (`Set-Location frontend; npm run build`, never bare
`tsc --noEmit`).
