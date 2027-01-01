"""The app's version: the one place it is written down.

Semantic versioning, three numbers, by decision 19 (docs/dev/decisions/19-release-versioning.md):
PATCH for fixes (a small addition that serves a fix included), MINOR for a new page, tool, job
type or setting, MAJOR when updating needs a manual step beyond `manage update`. The `release`
skill bumps this line in one commit to `main`, and the GitHub tag is `v` plus this value.
"""

__version__ = "1.11.0"
