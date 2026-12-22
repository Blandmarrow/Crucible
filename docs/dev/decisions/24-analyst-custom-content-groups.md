# Decision 24: Analyst visual search and custom content-group actions

**Status: living.**

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-22.
- **Status:** **Decided** (2026-12-22, by the user) on all items: read-only visual
  search, confirmed Custom-only content-group actions with Undo restoring both saved config
  and prior active grouping (with safe fallback), opt-in CPU CLIP text encoding,
  content-group filters in `ToolFilter`, and verification against the previously tested
  trial models. Amends [decision 23](23-analyst-content-groups.md) by exposing saved custom-group definitions
  (phrases, exclude phrases, paused state, example counts) to `breakdown(by="content")`
  under `identity` privacy and allowing `ToolFilter` to filter by active content groups.
  Health findings remain off.
- **Decision:**
  1. **Opt-in CPU CLIP text encoding (`ThresholdSettings.clip_text_on_cpu`):** add an
     app-wide toggle in Settings → Analyst (off by default). When enabled,
     `backend/ml/clip_text.py` loads QuickGELU CLIP ViT-L/14 on CPU on the default CPU pool
     (zero VRAM, never touching CUDA or `run_on_gpu`) and unloads after overlapping encodes
     finish. The toggle covers every CLIP text caller: `search_visual`, custom content
     groups, and `look_for`.
  2. **Read-only visual search tool (`search_visual`):** add a read-only analyst tool that
     runs `content_grouping.group_custom(..., independent=True)` in memory over stored CLIP
     vectors without mutating `content_custom_configs` or the active `content_groupings`.
     Accepts `phrases`, `exclude_phrases`, `example_images` (chat `image:N` numbers),
     `strictness`, optional `filter_number` (to search inside an existing chat filter), and
     `limit`. Returns coverage, total match count, CLIP-estimated caveat, top ranked
     `[[image:N]]` hits, and a few borderline hits so the analyst can inspect both with
     `view_images` in the same turn.
  3. **Saved-config visibility and `ToolFilter` content-group filtering:**
     - Extend `breakdown(by="content")` to include saved and paused custom groups from
       `content_custom_configs`, along with match phrases, exclude phrases, and example
       counts, with all user-authored text gated under `identity` privacy (outside
       `<dataset-data>`).
     - Allow `ToolFilter` (`count_images` and `sample_captions`) to filter by active content
       group (matched case-insensitively by name under the group's privacy category, or by a
       `content_group_filter` number previously issued by `breakdown(by="content")`, which
       needs only `numbers`) and optional `content_typical` (`most` or `least`). Raw DB
       group IDs stay refused.
     - Order `view_images` and `sample_captions` by `content_group_rank` (most typical
       first, or least typical first for `content_typical="least"`) when inspecting a
       content-group filter.
  4. **Confirmed custom content-group action (`update_content_groups`):**
     - A dedicated `crucible-content-groups` fenced block produces at most one bundled
       `chat_actions` row per reply using simple, forgiving patch lines (`add`, `edit`,
       `pause`, `enable`, `remove`, `mode`, `strictness`, `regroup`) so small local models
       never need to write JSON or repeat untouched groups (up to the 100-group cap).
       *(Amended 2026-12-22, by the user: in `edit`, `examples:` adds to the group's
       existing examples and `examples: none` clears them, while `phrases:` and `exclude:`
       still replace the full list; `breakdown(by="content")` shows phrases and excludes in
       full.)*
     - Offered only when `identity` privacy is on. Runs inline on Confirm (matching the
       modal's `POST /api/v1/content-groups/custom`), takes no dataset snapshot
       (`changes_images=False`, `snapshot="never"`), pins a config fingerprint against
       concurrent manual edits, and offers **Save & Regroup** vs **Save only** plus an
       **Edit groups…** shortcut to `ContentGroupsModal`.
     - **Custom-only scope (Decided 2026-12-22, by the user):** Auto regroup and Clear active
       groups stay in the Health/Gallery modal so small models do not lazily pick Auto when
       asked for custom groups or confuse clearing the active view with deleting saved groups.
     - **Undo (Decided 2026-12-22, by the user):** stores the prior config and active
       grouping mode on the action; Undo verifies no manual edit/regroup happened since,
       restores the saved config first, and restores the prior active grouping (clear / Auto /
       Custom) with a safe fallback to saved-config-only if CLIP is unavailable at Undo time.
  5. **Model trials:** extend `scripts/analyst_trials.py` with visual-search, combined
     content-filter, and custom-group create/edit conversations and verify them against the
     previously tested trial models (Gemini 2.5 Flash, Qwen 3.8 / Qwen 4, Gemma 4 12B)
     before shipping.
- **Rationale:**
  - Custom CLIP groups proved effective for finding visual subsets across large datasets.
    Combining a fast, zero-mutation `search_visual` tool with `ToolFilter` intersections and
    confirmed group-editing actions lets the analyst explore, visually verify with
    `view_images`, save reusable Gallery groups, and chain into `add_label`, `upscale`,
    caption edits, or two-stage `look_for` runs.
  - Opt-in CPU CLIP text encoding prevents single-GPU local-LLM setups from OOMing or
    evicting the chat model mid-turn.
  - Bundling a reply's group edits into one patch-based Confirm card avoids repeated
    confirmations and regroups when setting up multiple groups while keeping up to 100
    saved groups safe from accidental drops.
- **Rejected alternative(s):**
  - **Confirmed custom-group actions without a read-only visual search tool:** forces a
    stop-and-confirm round trip and clutters saved groups just to explore a visual query
    during curation.
  - **One `crucible-actions` line per group edit:** hits `MAX_ACTIONS` (5) when setting up a
    multi-group layout, forces repeated Confirm clicks and repeated CLIP regroups, and
    strains the one-line action parser with multi-field group definitions.
  - **Always running CLIP text on GPU:** risks VRAM contention when a local LLM is already
    resident during chat tool calls.
  - **Raw JSON action payloads for custom groups:** small local models (12B–35B) reliably
    handle simple line grammars (`crucible-notes`, `crucible-actions`) and frequently break
    strict JSON quoting.
- **How it's verified:** Landed topic docs
  ([content-groups.md](../analyst/content-groups.md),
  [tool-catalog.md](../analyst/tool-catalog.md),
  [content-group-actions.md](../analyst/content-group-actions.md),
  [action-card.md](../analyst/action-card.md),
  [chat-settings.md](../analyst/chat-settings.md)), backend unit tests (including the
  256-combination privacy sentinel matrix in `backend/tests/test_analyst_tools.py`,
  `backend/tests/test_chat_content_groups_action.py`, `backend/tests/test_content_groups.py`,
  `backend/tests/test_look_for_runs.py`, and `backend/tests/test_gpu_executor_guard.py`),
  Playwright e2e (`frontend/e2e/chat-content-groups.spec.ts` against `fake_llm.py`), and
  live runs of `scripts/analyst_trials.py` on the previously tested models.
