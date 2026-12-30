# Custom content-group actions (`update_content_groups`)

**Status: living.**

Decision 24 Stage 4 ([decision 24](../decisions/24-analyst-custom-content-groups.md)): the
analyst chat can propose creating, editing, pausing, enabling, removing, or regrouping
custom CLIP content groups through a dedicated `crucible-content-groups` fenced block. All
valid patch lines in a reply collapse into one `ChatAction` row
(`action="update_content_groups"`, `scope_kind="content_groups"`,
`scope_refs={"ops": [...]}`) that runs inline on Confirm through
`content_groups_service`, takes no dataset snapshot, and supports one-click Undo.

This file covers `backend/services/analyst_content_groups.py`: the block grammar and parser,
prompt section, in-memory patch simulation, fingerprinting, preview and choices, inline
execution with `committed_claim` and `dataset_lock`, save-first `partial` handling, and
Undo. Shared action machinery lives in [actions.md](actions.md) and
[action-lifecycle.md](action-lifecycle.md), the confirm card in
[action-card.md](action-card.md), the underlying content-group algorithms and tables in
[content-groups.md](content-groups.md), and the family hub is [../analyst.md](../analyst.md).

## Where things live

- `backend/services/analyst_content_groups.py`: `BLOCK_RE`, `parse_content_groups`,
  `prompt_section`, `config_fingerprint`, `simulate_patch`, `parse_and_prepare`,
  `action_title`, `scope_count`, `scope_ids`, `choices`, `detail`, `refusals`, `execute`,
  and `undo`.
- `backend/services/analyst_actions/`: registers `update_content_groups` in `ACTIONS`
  and appends `prompt_section` (`registry.py`; `scopes={"content_groups"}`,
  `needs={"numbers", "identity"}`, `inline=True`, `snapshot="never"`,
  `invalidates="content_groups"`, `changes_images=False`), calls `parse_and_prepare` in
  `store` (`parser.py`), and runs `committed_claim` in `_run_inline` and `undo`
  (`lifecycle.py`).
- `backend/services/content_groups_service.py`: `dataset_lock(dataset_id)` and `_locked`
  parameters on `regroup`, `save_custom_config`, `clear_grouping`, `delete_custom_config`,
  and `regroup_custom`.
- `backend/tests/test_chat_content_groups_action.py`: unit and API tests for parser,
  privacy gating, confirm/save/regroup, partial failure, stale refusals, and Undo.

## The `crucible-content-groups` block and parser

`BLOCK_RE` matches one or more fenced `crucible-content-groups` blocks (case-insensitive,
closing fence at line start or end of text). `frontend/src/api/chats.ts::stripBlocks` hides
the block from the displayed reply, including mid-stream.

`parse_content_groups(text)` is forgiving about surface form and strict about meaning, and
**strictly linear-time** in input length (no two adjacent whitespace quantifiers; hard caps
`MAX_OPS = 120`, `MAX_NAME_LEN = 120`, `MAX_PHRASE_LEN = 200`, `MAX_LINE_LEN = 8192`):

- **Leading list markers** (`- `, `* `, `• `, `1. `, `2) `) are stripped before matching.
- **Verbs and aliases (`_VERB_MAP`):**
  - `add "Name"` (optional pipe fields; bare `add "Name"` creates a name-fallback group)
  - `edit "Name" | ...` (at least one pipe field required; unspecified fields stay untouched)
  - `pause "Name"` (alias `disable`)
  - `enable "Name"` (aliases `unpause`, `resume`)
  - `remove "Name"` (alias `delete`)
  - `mode: linked | independent`
  - `strictness: off | loose | balanced | strict`
  - `regroup` (re-runs custom grouping with the saved groups)
- **Pipe fields on `add` and `edit` (`_FIELD_MAP`):**
  - `rename:` / `name:` (`edit` only; quoted or unquoted, no quotes or newlines)
  - `phrases:` / `phrase:` / `match:` (`;`-separated, up to `MAX_PHRASES_PER_GROUP` = 20)
  - `exclude:` / `excludes:` / `exclude_phrases:` (`;`-separated, up to 20)
  - `examples:` / `example:` (chat image ref numbers: `images:1,4`, `image:1`, `1, 4`, or
    `[[image:1]], [[image:4]]`, up to `MAX_EXAMPLES_PER_GROUP` = 50; never raw DB IDs). In
    `edit`, `examples:` **appends** to the group's existing examples (deduplicating and
    enforcing the 50-example cap), while `phrases:` and `exclude:` replace the group's full
    list; `examples: none` clears all examples.
  - `paused` / `disabled` / `enabled` standalone flags
  - `none` or `""` clears `phrases`, `exclude`, or `examples` on both `add` and `edit`
    (preventing small models that write `add "X" | exclude: none` from encoding literal
    `"none"` as a CLIP phrase).
- **Malformed lines** (duplicate pipe field, unknown field, invalid ref token, over-cap
  counts, trailing text on `pause`/`enable`/`remove`, or empty `edit`) are dropped cleanly.

`prompt_section(tools=True)` writes the block instructions and is appended by
`analyst_actions.prompt_section` only when `update_content_groups` is offered (`numbers`
and `identity` both on). It omits `examples: images:...` syntax when tools are not offered,
reminds models that `update_content_groups` is an action rather than a tool, and frames
custom groups as CLIP-estimated and approximate.

## Patch simulation, store-time validation, and fingerprinting

`config_fingerprint(cfg)` computes a SHA-256 hex digest of the canonicalized
`content_custom_configs` state (`had_config`, `groups`, `strictness`, `independent`).

`simulate_patch(cfg, ops, ref_map, *, drop_invalid=False) -> PatchPlan` applies `ops` in
memory against the dataset's live `ContentCustomConfig` using case-insensitive group name
matching (`casefold()`):

- At **`store` time (`parse_and_prepare`)**, example ref numbers are resolved via
  `analyst_refs.resolve_images`. When an op's explicit `examples:` resolves to zero live
  images, an example-only `add` (no phrases) is dropped so it never becomes a name-fallback
  group, an `add` with phrases is kept without its examples, and an `edit` drops only its
  `examples` field (and is dropped as a whole only if no other edited fields remain).
  `simulate_patch(..., drop_invalid=True)` then drops no-ops, unknown targets, duplicates,
  over-cap adds (> `MAX_CUSTOM_GROUPS` = 100), over-cap example appends
  (> `MAX_EXAMPLES_PER_GROUP` = 50), standalone `mode`/`strictness` with no groups, and
  invalid explicit `strictness: off` (when `independent` or 1 enabled group). If at least
  one effective op survives, `store` writes one `ChatAction` row with
  `scope_refs={"ops": ops}`.
- At **`preview` and `confirm` time (`drop_invalid=False`)**, invalid ops produce
  human-readable messages in `plan.errors` (shown as card refusals). If a prior `strictness`
  of `"off"` becomes invalid because the patch switches to Independent mode or leaves 1
  enabled group (without explicitly setting `strictness: off`), `simulate_patch` adjusts it
  to `"balanced"` and adds a note.
- **Moved (foreign) example images:** `_classify_examples` partitions every example ID across
  all `target_groups` (enabled and paused) into `valid_with_vec`, `no_vector`, `foreign`
  (now in another dataset), and `missing` (deleted). `_prepare` strips `foreign` IDs from
  `target_groups` so an untouched group's moved example never blocks saving or regrouping,
  and `detail` reports moved, vectorless, and missing saved examples with distinct notes.

## Preview, choices, and stale checks

`_prepare(db, dataset_id, s)` loads the live `ContentCustomConfig`, active
`ContentGrouping`, vector coverage (via `STATS_SCAN_INDEX`), and simulated `PatchPlan`,
caching it on `Scope.cache` for the request.

- **`choices`:** returns `key="apply"` with **Save & Regroup** (default) and **Save only**
  when regrouping is possible. When regrouping cannot run (all groups paused, all groups
  removed, 0 CLIP vectors, or phrase/exclude groups present while `clip_available()` is
  False), it falls back to **Save only** with a note explaining why. Example-only groups
  still offer **Save & Regroup** without PyTorch/CLIP. A `regroup`-only patch offers
  **Regroup now** (or a refusal when regrouping cannot run).
- **`detail`:** returns `config_fingerprint`, `grouping_id`, `can_regroup`, and `notes`
  (human-readable diff lines, resulting group/mode/strictness summary, and skipped missing
  or vectorless example notes). Confirm checks `body.detail == live_detail` **before**
  `_check_choice`, so a concurrent manual edit that changes available choices returns 409
  ("Your custom content groups changed since the card was shown…") rather than 422.
- **`scope_ids` / thumbnails:** returns deduplicated example image IDs referenced by the
  patch (`Scope.words()` is `"Example images"`), shown as thumbnails on the card.

## Inline execution, lock order, and save-first `partial`

`update_content_groups` runs inline in Confirm (`inline=True`, `snapshot="never"`,
`changes_images=False`) so Confirm completes in the request without waiting behind a slow
caption job, matching the modal's `POST /api/v1/content-groups/custom`.

- **Lock-order rule (`committed_claim` + `dataset_lock`):** SQLite allows one writer at a
  time, while `content_groups_service` serializes mutations per dataset under an in-process
  `asyncio.Lock` (`dataset_lock(dataset_id)`). If `_run_inline` held an open SQLite write
  transaction from `_claim` while waiting for `dataset_lock` (or running CLIP encoding), a
  concurrent modal save holding `dataset_lock` and waiting to commit SQLite would cause an
  AB-BA deadlock. Therefore, for `scope_kind == "content_groups"`, `_run_inline` commits
  the `pending → running` claim first (`committed_claim = True`), releasing SQLite's write
  lock before calling `execute`.
- Inside `execute`, `async with content_groups_service.dataset_lock(dataset_id)` re-reads
  live state (`use_cache=False`, with `.execution_options(populate_existing=True)` on the
  `ContentCustomConfig` and `ContentGrouping` queries so `expire_on_commit=False` never
  returns stale identity-map rows loaded earlier in `_confirm`), re-checks
  `config_fingerprint` and `grouping_id` atomically, and passes `_locked=True` to
  `save_custom_config` or `regroup_custom`. If pre-mutation checks fail, `_run_inline`
  reverts the row to `pending` and returns 409; on an unexpected exception it marks the row
  `failed` so a card is never wedged at `running`. On the frontend, `ActionList.tsx`'s
  `RunningLine` polls the chat every 2 s while a `running` card has no `job_id`, so a page
  reload or second tab never sticks on `"Running…"`.
- **Save-first `partial` outcome:** `regroup_custom` saves and commits
  `content_custom_configs` before reading vectors or running CLIP encoding. If regrouping
  then fails (e.g. CLIP encoding error or 0 vectors) after the config fingerprint changed,
  `execute` rolls back the failed regroup step, writes a `ChatActionChange(kind="content_groups")`
  row recording the prior state and `after_hash`, and returns `Outcome("partial", ...)`,
  omitting `result.summary` so the card renders the amber warning without a green success
  line. `ActionOut.undoable` and `analyst_actions.undo` accept both `"done"` and `"partial"`
  so a `partial` card still offers one-click Undo.

## Undo

`execute` records one `ChatActionChange` row (`kind="content_groups"`, `after_hash=after_fp`,
and `before` JSON holding `had_config`, `config_changed`, `config`, `grouping_mode`,
`grouping_id`, `active_custom` — snapshotted from active `ContentGroup` rows when the prior
grouping was custom — `grouping_changed`, and `after_grouping_id`).

`analyst_actions.undo` claims `done`/`partial → undone`, commits the claim first under the
same `committed_claim` lock-order rule, and calls `analyst_content_groups.undo`:

1. Inside `dataset_lock(dataset_id)`, re-reads `ContentCustomConfig` and `ContentGrouping`
   with `populate_existing=True` and verifies live `config_fingerprint` still equals
   `after_hash` (and, when `grouping_changed` is true, that live `ContentGrouping.id` still
   equals `after_grouping_id`). Any manual edit or regroup since the action raises 409
   before mutating anything, and `analyst_actions.undo` restores the card's previous status.
2. When `config_changed` is true, restores the prior saved config first
   (`save_custom_config(..., _locked=True)` if `had_config`, dropping any example images
   that have since moved to another dataset, else `delete_custom_config(..., _locked=True)`).
3. If `grouping_changed` is true, restores the prior active grouping (`None` →
   `clear_grouping(..., clear_saved=False, _locked=True)`, `"auto"` → `regroup(..., _locked=True)`,
   `"custom"` → `regroup_custom(..., _locked=True, _save_config=False)` using the recorded
   `active_custom` snapshot, with foreign examples stripped, so restoring an active grouping
   that differed from saved drafts never overwrites `content_custom_configs`). When Step 3
   creates a new `ContentGrouping` row to replace `grouping_id`, `_rebind_grouping_id`
   updates earlier undoable `content_groups` change rows on that dataset whose
   `after_grouping_id` matched `grouping_id`, so stacked Save & Regroup cards can be undone
   in LIFO order while still refusing Undo if a manual regroup intervened. Any error in
   Step 3 (such as CLIP unavailable or a DB error at Undo time) is caught and rolled back
   without losing Step 2's restored saved config, logging the pre-captured `action_id`
   scalar and persisting a clear `undo_summary`.

## Tests

`backend/tests/test_chat_content_groups_action.py`:

- **Parser:** `test_parser_reads_forgiving_forms`, `test_parser_drops_malformed_lines`,
  and `test_parser_linear_time_on_long_whitespace` (40k spaces in linear time).
- **Privacy gating:** `test_identity_off_hides_and_ignores_update_content_groups` (prompt
  omits the block and `store` ignores any block when `identity` is off).
- **Confirm, Save & Regroup, Save only, and partial edits:**
  `test_create_batch_save_and_regroup_and_undo_to_empty`,
  `test_partial_edit_preserves_untouched_groups_and_save_only`,
  `test_strictness_off_auto_adjust_and_remove_all_groups`, and
  `test_regroup_only_and_zero_vector_save_only`.
- **Save-first `partial` and torch-free example-only:**
  `test_save_first_partial_on_clip_failure_and_example_only_without_clip`.
- **Stale guards and Undo restoration:**
  `test_stale_config_refused_on_confirm_and_undo_after_manual_edit`,
  `test_undo_restores_auto_and_custom_groupings_and_handles_clip_unavailable`, and
  `test_undo_refused_after_manual_regroup_and_deleted_examples_and_standalone_mode`.

End-to-end Playwright coverage lives in `frontend/e2e/chat-content-groups.spec.ts`
([action-card.md](action-card.md) § The card).
