# Decision 23: Content groups (Auto and Custom) are readable by the analyst chat

**Status: living.**

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-20.
- **Status:** **Decided** (2026-12-20, by the user). Supersedes the chat-exclusion clauses of
  [decision 21's batch H amendment](21-dataset-analyst-content-balance.md) (rulings 16 and 18)
  and [decision 22](22-user-chosen-content-groups.md) (its final bullet). Health findings stay
  withdrawn.
- **Decision:**
  - **Expose both Auto and Custom content groups to the analyst chat** through three paths:
    1. **`breakdown(by="content")`**: reports the active grouping's mode (`Custom` or `Auto`),
       strictness (for Custom), age, CLIP-vector coverage, staleness counts (`added`, `removed`,
       `cleared`), and each group's live count, share, and numbered `[[filter:N]]` link so the
       model can cite it or pass `filter_number=N` to `sample_captions`, `view_images`, or an
       action. With no grouping, it reports coverage and points at the Health and Gallery pages
       (tools stay read-only).
    2. **One compact `numbers` cue in base context (`summary_line`)**: when a grouping exists,
       the "Also here" line notes the mode, group count, coverage percent, and staleness count
       with zero group names, prompting the model to call `breakdown(by="content")` when relevant.
    3. **User-attached gallery filters**: `content_group` and `content_typical` remain refused
       on `ToolFilter` (so the model never guesses raw group IDs), while users can attach a
       gallery content-group filter to a chat message. *(Amended 2026-12-22 by
       [decision 24](24-analyst-custom-content-groups.md): `ToolFilter` now accepts active
       content groups by name or `content_group_filter` number plus `content_typical`, while
       still refusing raw group UUIDs.)*
  - **Keep Health findings off:** `content_dominant` and `content_thin` stay withdrawn.
  - **Frame every group as CLIP-estimated, never ground truth:** `breakdown(by="content")`
    explicitly labels Custom groups as CLIP-estimated (approximate, not ground truth) and adds
    an extra caveat for Auto clusters (unsupervised CLIP clusters that may group along mixed
    visual axes), always paired with coverage and staleness counts.
  - **Privacy categories for group names:**
    - Custom group names (`kind="custom"`) go under **`identity`** (user-authored names, like
      dataset name, goal, and snapshot names — off by default on paid providers), cleaned and
      outside `<dataset-data>`.
    - Auto group names (`kind="auto"` with `name` set) go under **`tags`** (when
      `category="Tags"`) or **`captions`** (when `category="Captions"`), cleaned and inside
      `<dataset-data>`.
    - `Other / Unmatched` (`kind="other"`) and unnamed Auto groups (`Group N`) are Crucible's
      own constants under **`numbers`**.
    - Raw CLIP match phrases (`phrases` and `exclude_phrases`) are omitted from chat outputs.
      *(Amended 2026-12-22 by [decision 24](24-analyst-custom-content-groups.md):
      `breakdown(by="content")` now emits saved and active custom match phrases, exclude
      phrases, paused state, and example counts under `identity` privacy.)*
- **Rationale:**
  - With Custom groups ([decision 22](22-user-chosen-content-groups.md)) live on both Health
    and Gallery, hiding content groups from the analyst created a blind spot whenever users
    asked the analyst about dataset balance or sent a content-group gallery filter to chat.
  - Keeping Health findings off avoids presenting loose CLIP clusters as automated warnings,
    while explicit "CLIP-estimated" framing, coverage, staleness, and `[[filter:N]]` links let
    the analyst discuss groups cautiously and inspect them with `view_images` or
    `sample_captions`.
  - Using `breakdown(by="content")` adds zero new top-level tools (keeping the registry at 10
    tools for small local models) and reuses the single privacy choke point
    (`analyst_context.render_tool_result`).
- **Rejected:**
  - **Keeping all content groups hidden from chat:** leaves the analyst unable to answer
    questions about groups the user explicitly defined or filtered in Gallery.
  - **Exposing Custom groups only (hiding Auto):** forces users who only ran Auto grouping to
    rebuild custom groups just to discuss balance in chat; explicit caveats handle Auto's
    looser clusters cleanly.
  - **Re-enabling `content_dominant` / `content_thin` Health findings:** CLIP clusters still
    failed the H1 odd-one-out bar on single-show frames, so automated Health findings remain
    inappropriate.
  - **Sending raw CLIP `phrases` / `exclude_phrases` to chat:** adds prompt bloat and extra
    user-authored text without helping balance analysis.
- **How it's verified:** Backend tests in `backend/tests/test_analyst_tools.py` (including the
  256-combination privacy sentinel matrix covering Auto `Tags`, Auto `Captions`, Custom
  `identity`, `Other / Unmatched`, and omitted match phrases) and
  `backend/tests/test_analyst_context.py`, plus live small-model trials in
  `scripts/analyst_trials.py`.
