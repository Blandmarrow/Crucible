---
name: release
description: Cut a Crucible release on GitHub — pick the version number (semantic, three numbers), draft user-facing release notes from the PRs merged since the last tag, bump backend/version.py, tag vX.Y.Z and publish. Use when asked to release, ship a version, tag, bump the version or write release notes.
---

# Releasing Crucible

The rules this follows are decision 19 (`docs/dev/decisions/19-release-versioning.md`):
three-number semantic versions, tags `vX.Y.Z`, notes written for users. Read it if a bump
is not obvious. A release is public and outward-facing: **nothing is tagged or published
until the user has approved both the number and the notes** (step 6).

Run from the repo root in Git Bash.

## 1. Preflight

```bash
git fetch -q origin && git status -sb | head -1     # on main, clean, "## main...origin/main" with no ahead/behind
gh run list --branch main --limit 3                 # the newest run on main is green
```

Stop and report if `main` is dirty, ahead or behind, or its latest CI run failed. The
Windows backend job runs only on `main` (decision 11), so this is where its result counts.

## 2. Smoke test

Skip this step if Step 1 showed `main` is clean and matches `origin/main` **and** CI on
that exact commit already passed (`backend-tests`, `frontend-build`, and `e2e-smoke` all
green) — quote the green CI run instead of repeating the suite locally.

Otherwise (local edits, missing/pending CI, or a failed check), run the `qa-smoke` skill
and quote each stage's result line. Stop on a failure.

## 3. Gather what changed

```bash
last=$(git describe --tags --abbrev=0 origin/main)  # the previous release tag
git log --oneline --merges "$last"..origin/main     # merged PRs
git log --oneline --no-merges --first-parent "$last"..origin/main   # direct commits to main
```

For each PR, read its title and the top of its body with
`gh pr view <n> --json title,body`. Sort each into **user-facing feature**, **faster**,
**user-facing fix**, or **leave out** (docs, roadmap, refactors, tests, CI). A direct commit
gets the same treatment; it has no PR number, so name it by what it fixed.

Then look for anything a user must act on or should expect on update: a new Alembic
migration under `backend/alembic/versions/` (read its docstring; does it clear or relabel
data?), a changed setting or env var, a new prerequisite in `manage.ps1`/`manage.sh`, an
outside service that changed (a host, an API).

## 4. Pick the number

From the current `backend/version.py`, by decision 19:

- any manual step beyond `manage update` → **MAJOR**
- otherwise a new capability (a new page, tool, job type or setting) → **MINOR**
- otherwise → **PATCH**: fixes, including a small addition that serves a fix, such as a
  better view of data an existing screen already shows (decision 19's 2026-12-17
  amendment; v1.6.1 is the example). Size alone never makes a minor.

State the choice and its reason in one line.

## 5. Draft the notes

Write them to the scratchpad as `release-notes-vX.Y.Z.md`, in this shape. Omit an empty
section, and omit **Update notes** entirely when there is nothing to say.

```markdown
## Update notes
- **<What to do or expect.>** <Why, in one or two sentences, with the exact page and button names.> (#PR)

## What's new
- **<Feature name as the UI shows it>**: <what it does and where to find it>. (#PR)

## Faster
- <What got faster, for whom.> (#PR)

## Fixes
- <What was wrong, from the user's side, and what happens now.> (#PR)

**Full changelog**: https://github.com/Blandmarrow/Crucible/compare/<last tag>...vX.Y.Z
```

Write for users, not maintainers: short sentences, UI names rather than code names, one line
per change. Check every page, button and setting name in Update notes against the user docs
in `docs/` or the code, since a wrong button name in an instruction is worse than none.

## 6. Stop for approval

Show the user the number, the one-line reason and the full notes. Wait for their OK or
edits. Do not continue without it.

## 7. Bump the version

Skip this step if a commit since the last tag already set `backend/version.py` to the new
number.

The bump is one commit straight to `main`, with no branch and no PR (the user's call of
2026-12-17, at v1.6.0): it changes one line and the roadmap, on a `main` that steps 1 and 2
have just found green, and the release it belongs to is already approved.

```bash
git status -sb | head -1                 # still "## main...origin/main", nothing ahead or behind
# edit backend/version.py: __version__ = "X.Y.Z"
# add the release to docs/dev/roadmap.md § Landed
python -m pytest backend/tests/test_version.py -q    # 2 passed
python scripts/check_docs.py                         # the roadmap changed
```

Commit only those two files (in PowerShell, pass the message through a file,
`git commit -F <file>`), then `git push origin main`. The push starts CI on `main`. It does
not hold the release back: step 9 reads its result.

Use a branch and a PR after all when the bump cannot be this small: `main` is protected by
then, or the release needs another change with it.

## 8. Publish

```bash
sha=$(git rev-parse origin/main)
git show "$sha":backend/version.py | grep __version__   # must say X.Y.Z
gh release create vX.Y.Z --target "$sha" --title "Crucible X.Y.Z" --notes-file <scratchpad>/release-notes-vX.Y.Z.md
```

Publishing the release automatically triggers `.github/workflows/release-portable.yml`, which builds and attaches `Crucible-vX.Y.Z-windows-portable.zip` and its `.sha256` checksum (~1–2 min).

## 9. Verify and report

The bump's CI on `main` first, since nothing waited for it in step 7:

```bash
gh run list --branch main --commit "$sha" --json workflowName,status,conclusion
gh run list --workflow release-portable.yml --limit 2
```

A blocking check that failed there is reported at the top, with the release already out;
the Windows backend job takes hours and is advisory, so say that it is still running rather
than wait for it.

```bash
gh release list --limit 2                                # vX.Y.Z on top, marked Latest
gh release view vX.Y.Z --json isDraft,name,targetCommitish,url
git fetch -q --tags origin && git show vX.Y.Z:backend/version.py | grep __version__
```

`gh release view --json` has no `isLatest` field, so read Latest from the list. Pass
`--target` the **full** SHA, as step 8's `git rev-parse` does: GitHub answers a short one
with a 422 saying the tag is not valid, and creates nothing.

Report the release URL, that it is marked Latest, and that the tag's `backend/version.py`
matches the tag. If anything differs, say so; do not delete or move a published tag
without asking the user.
