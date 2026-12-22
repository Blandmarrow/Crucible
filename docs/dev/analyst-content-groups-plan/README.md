# Analyst visual search and custom content-group actions

**Status: transient.** Design and implementation plan for giving the dataset analyst
read-only CLIP visual search, combined content-group filtering, opt-in CPU CLIP text
encoding, and confirmed custom content-group actions. Its place in the order is in
[../roadmap.md](../roadmap.md); the architectural rulings are in
[decision 24](../decisions/24-analyst-custom-content-groups.md). When a stage lands, move
its durable details into the topic files that own the code
(`docs/dev/analyst/content-groups.md`, `docs/dev/analyst/tool-registry.md`,
`docs/dev/analyst/actions.md`, `docs/dev/analyst/action-card.md`,
`docs/dev/analyst/chat-settings.md`, `docs/dev/analyst/trials.md`) and user docs
(`docs/analyst-chat.md`, `docs/analyst-suggestions.md`, `docs/content-groups.md`,
`docs/llm-providers.md`), and delete the stage from here. Delete this folder once every
stage has merged.

## Invariants to preserve

- **Single privacy choke point:** every string an LLM sees from `breakdown(by="content")`,
  `search_visual`, or `ToolFilter` passes through `analyst_context.render_tool_result` as
  typed `ContextItem`s (`docs/dev/analyst.md` § Invariants). Every new text path is covered
  by the 256-combination sentinel matrix in `backend/tests/test_analyst_tools.py`.
- **Confirmed mutations only:** `search_visual` and `breakdown(by="content")` never write to
  `content_custom_configs` or `content_groupings`. All custom-group mutations run only from
  a claimed `chat_actions` row through `content_groups_service`, preserving its
  save-before-regroup guarantee.
- **One GPU thread (PM-035):** CPU CLIP text encoding runs on the default CPU executor,
  never touches CUDA or `backend/ml/device.py::get_device()`, and its enclosing function is
  explicitly exempted in `ML_CPU_DISPATCHES` in `backend/tests/test_gpu_executor_guard.py`.
- **No snapshots and no Health findings:** content groups do not modify images and are not
  mirrored on `VersionImageState`, so `update_content_groups` uses `changes_images=False`
  and `snapshot="never"`. Health findings stay off, and every chat output frames CLIP
  groups and visual search results as approximate, not ground truth.
- **No raw IDs from the model:** example images use chat `image:N` refs resolved through
  `backend/services/analyst_refs.py` (which enforces dataset ownership); content-group
  filters use active group names or `breakdown` filter numbers, never raw DB IDs.

## Schema changes

Only one new column is needed across the whole feature (one Alembic migration, verified with
`python scripts/check_migrations.py`):

- `ThresholdSettings.clip_text_on_cpu` (`Boolean`, `nullable=False`, `server_default="0"`)
  in `backend/models/threshold_settings.py`.

`ChatAction` and `ChatActionChange` in `backend/models/chat.py` already hold the required
JSON and text columns (`scope_kind="content_groups"`, `scope_refs={"ops": [...]}`,
`choice`, `result`, and `ChatActionChange(kind="content_groups", before=..., after_hash=...)`).

## Stage 1 — Opt-in CPU CLIP text encoding (`clip_text_on_cpu`)

Goal: let users on tight single-GPU rigs run CLIP text encoding on CPU (0 VRAM) across
visual search, custom content groups, and `look_for`.

1. **Setting & migration:**
   - Add `clip_text_on_cpu` to `ThresholdSettings`, `backend/services/threshold_service.py`
     (`DEFAULTS`), and `backend/routers/settings.py` (`ThresholdsOut`, `ThresholdsUpdate`,
     and the thresholds `GET`/`PUT` routes).
   - Generate the Alembic migration and verify with `python scripts/check_migrations.py`.
2. **CPU path in `backend/ml/clip_text.py`:**
   - Add `on_cpu: bool = False` to `encode_text` and `encode_texts` (and a small async
     helper or caller lookup reading `ThresholdSettings.clip_text_on_cpu` in
     `backend/services/content_groups_service.py`, `backend/services/look_for_service.py`,
     and the Stage 3 tool).
   - Add `_run_with_clip_cpu(fn)` using a dedicated `_cpu_state_lock` and refcount mirroring
     `_run_with_clip`: builds QuickGELU `ViT-L-14` via `aesthetic_scorer.build_clip_vit_l14`
     explicitly on `torch.device("cpu")`, encodes in batches of 128 on the default CPU
     executor (`loop.run_in_executor(None, ...)`), and frees the CPU model (`del` +
     `gc.collect()`) once the last overlapping encode finishes.
   - Register `("clip_text.py", "_run_with_clip_cpu")` in `ML_CPU_DISPATCHES` in
     `backend/tests/test_gpu_executor_guard.py`.
   - Keep `phrases == []` returning an empty `(0, 768)` array without loading any model.
3. **Settings UI:**
   - Add a **CLIP text queries on CPU** checkbox section to
     `frontend/src/components/settings/AnalystPanel.tsx` (following the pending-checkbox
     pattern used by `ActionSnapshots` in `docs/dev/analyst/chat-settings.md`), noting
     0 VRAM and ~500 MB RAM while running, and that it applies to analyst visual search,
     custom content groups, and Look For.
   - Update `frontend/src/api/settings.ts` types.
4. **Tests:**
   - Unit tests for CPU vs GPU dispatch, deduplication, empty phrases, overlapping CPU
     loads/unloads, threshold settings round-trip, and `backend/tests/test_gpu_executor_guard.py`.

## Stage 2 — Saved-config visibility, `ToolFilter` content groups, and rank-ordered sampling

Goal: let the analyst read saved/paused custom groups and combine active content groups
with every other gallery filter during curation.

1. **`summary_for_analyst` and `breakdown(by="content")`:**
   - Extend `content_groups_service.summary_for_analyst` to also load
     `content_custom_configs` (each saved group's `name`, `phrases`, `exclude_phrases`,
     `example_count`, `enabled`, plus saved `strictness` and `independent`).
   - Update `backend/services/analyst_breakdown.py` (`by == "content"`):
     - If no active grouping exists yet, still report any saved custom draft (count of
       saved/paused groups, and details under `identity`).
     - When an active grouping exists, include saved/paused custom groups and, when
       `identity` is on, show each custom group's match phrases, exclude phrases, and
       example count (cleaned, outside `<dataset-data>`, bounded by `limit` and concise
       per-line formatting so results stay within `TOOL_ITEM_MAX_CHARS`).
     - When `identity` is off, withhold custom names and phrases as withheld `identity`
       items while keeping counts and `[[filter:N]]` links under `numbers`.
2. **`ToolFilter` content-group support in `backend/services/analyst_tools.py`:**
   - Add three optional fields to `ToolFilter` and its JSON schema:
     - `content_group: str | None` — active group name matched by `casefold()` (plus
       `"Other / Unmatched"` and Auto `"Group N"`). Raw UUIDs are never matched.
     - `content_group_filter: int | None` — a `[[filter:N]]` number previously issued by
       `breakdown(by="content")` (extracts its `content_group` ID so models can combine
       groups with other filters even when `identity` is off).
     - `content_typical: Literal["most", "least"] | None` — requires `content_group` or
       `content_group_filter`.
   - Privacy gates in `_filter_refusal`:
     - `content_group` matching a Custom group requires `identity`; Auto `Tags` requires
       `tags`; Auto `Captions` requires `captions`; `"Other / Unmatched"`, `"Group N"`, and
       `content_group_filter` require only `numbers`.
     - If `identity` is off and the model passes a non-constant `content_group` name, refuse
       without revealing whether a custom group with that name exists.
   - Unknown group name (when privacy permits) returns a short error naming close active
     groups in their proper privacy category (mirroring unknown `labels`).
   - Reject combining both `content_group` and `content_group_filter` in one filter.
3. **Rank-ordered inspection in `view_images` and `sample_captions`:**
   - When the resolved `FilterSpec` carries `content_group`, order `_sample_page` /
     `sample_captions` pages by `content_groups_service.rank_subquery(content_group)`
     (`asc` for default and `content_typical="most"`, `desc` for `content_typical="least"`),
     tie-breaking by `Image.rowid`, instead of caption-length strata. Tell the model the
     ordering in the tool header line.
4. **Tests:**
   - Extend `backend/tests/test_analyst_tools.py` (including the 256-combination sentinel
     matrix for saved phrases, exclude phrases, paused custom groups, and `ToolFilter`
     privacy gates) and `backend/tests/test_analyst_refs.py`.

## Stage 3 — Read-only visual search tool (`search_visual`)

Goal: let the analyst run ad-hoc CLIP visual queries during a turn, inspect top and
borderline hits with `view_images`, and refine phrases without mutating saved groups.

1. **Tool contract in `backend/services/analyst_tools.py`:**
   - Register `search_visual` (`needs=("numbers",)`):
     - `phrases: list[str]` (default `[]`, max 20 items, max 120 chars each)
     - `exclude_phrases: list[str]` (default `[]`, max 20 items, max 120 chars each)
     - `example_images: list[int]` (default `[]`, max 20 chat image numbers)
     - `strictness: Literal["loose", "balanced", "strict"]` (default `"balanced"`)
     - `filter_number: int | None` (optional chat filter number to restrict candidates)
     - `limit: int` (default 12, bounds 1..30)
   - Validation: require at least one non-empty phrase or one resolved example image with a
     stored CLIP vector; check `filter_number` via `_stored_refusal` when provided.
2. **Execution helper in `backend/services/content_groups_service.py`:**
   - Add a read-only `search_visual(...)` helper that reads stored vectors for the dataset
     (or for the `filter_number` subset via `_apply_image_filters`), encodes unique
     `phrases + exclude_phrases` via `clip_text.encode_texts(..., on_cpu=...)` (skipped when
     empty), and runs `content_grouping.group_custom(..., independent=True)` on the default
     CPU executor.
   - Return a clear tool error (never a 500) when 0 images have vectors or when `open_clip`
     / torch is unavailable for phrase encoding (example-only searches succeed without
     CLIP).
3. **Output formatting (`ContextItem`s):**
   - Header (`numbers`, `own=True`): vector coverage, total matches out of candidate count,
     strictness used, and explicit "CLIP-estimated visual match (approximate, not ground
     truth)" caveat.
   - Number all returned images via `analyst_refs.number_images`.
   - **Top matches** (up to `limit`, highest score first): `[[image:N]]` with score
     (`numbers`) and optional base file name label (`file_names`).
   - **Borderline matches** (up to 4 lowest-scoring matches that still passed the cutoff,
     disjoint from Top matches) so the analyst can check threshold accuracy with
     `view_images`.
4. **Prompt guidance in `backend/services/analyst_context.py`:**
   - Briefly explain in `TOOLS_PROMPT` when to use `search_visual` (fast CLIP search to find
     and inspect visual subsets, optionally chained with `view_images` and `filter_number`)
     versus `look_for` (slower vision-LLM yes/no check on every image, great as a second
     stage on a narrowed filter).
5. **Tests:**
   - Mocked `encode_texts`, example-only search without CLIP, `filter_number` scoping and
     privacy refusal, borderline slice, missing CLIP / zero-vector errors, and inclusion in
     the 256-combination sentinel matrix in `backend/tests/test_analyst_tools.py`.

## Stage 4 — Confirmed custom content-group action (`update_content_groups`) and Undo

Goal: let the analyst propose creating, editing, pausing, enabling, removing, and
regrouping custom content groups in one confirmable patch card with one-click Undo.

1. **Dedicated fenced block (`crucible-content-groups`) and linear parser:**
   - New parser module or section in `backend/services/analyst_actions.py` (or a sibling
     helper module imported by it) reading a `crucible-content-groups` fenced block.
   - Forgiving, linear-time line grammar (no adjacent whitespace quantifiers):
     - `add "Name" | phrases: p1; p2 | exclude: e1; e2 | examples: images:1,4 | paused`
     - `edit "Name" | rename: "New name" | phrases: ... | exclude: ... | examples: ...`
       (unspecified fields remain untouched; `exclude: none` or `examples: none` clears
       that field)
     - `pause "Name"` / `enable "Name"` / `remove "Name"`
     - `mode: linked` or `mode: independent`
     - `strictness: off | loose | balanced | strict`
     - `regroup`
   - All valid lines from one block collapse into **one** `ChatAction` row
     (`action="update_content_groups"`, `scope_kind="content_groups"`,
     `scope_refs={"ops": [...]}`).
   - Strict meaning: drop malformed lines; drop the whole block if no valid op remains;
     resolve `images:...` via `analyst_refs.resolve_images` at store time (keeping only live
     dataset ref numbers); enforce `content_groups_service` limits (`MAX_CUSTOM_GROUPS=100`,
     `MAX_PHRASES_PER_GROUP=20`, `MAX_EXAMPLES_PER_GROUP=50`, valid strictness/mode pairs).
   - Offered in prompt and accepted at `store` only when `identity` privacy is on
     (`needs=("numbers", "identity")`).
2. **Preview, Confirm (inline), and Undo in `backend/services/analyst_actions.py`:**
   - Register `update_content_groups` with `inline=True`, `snapshot="never"`,
     `changes_images=False`, `invalidates="content_groups"`.
   - **Preview:**
     - Apply `ops` in memory onto the current `content_custom_configs` to build the proposed
       target config and validate it against `content_groups_service` rules.
     - Compute `config_fingerprint` (SHA-256 of canonical current `content_custom_configs`
       JSON) and pin it in `detail`.
     - Return human-readable `detail.notes` summarizing every add, edit (old → new), pause,
       enable, remove, and mode/strictness change, plus `sample_ids` of all proposed example
       images so the card shows their thumbnails.
     - Offer choice `apply`:
       - `save_and_regroup`: default when ≥1 vector exists, ≥1 group is enabled, and CLIP
         text encoding is available (or no phrases are used). Otherwise disabled with a
         clear note.
       - `save_only`: saves draft config without running grouping.
   - **Confirm (`execute`):**
     - Conditional claim (`pending` → `running`); verify `config_fingerprint` matches live
       config (409 on hand edit since preview).
     - Record pre-state (`before_config`, `before_grouping_mode`, `before_grouping_id`) and
       call `content_groups_service.save_custom_config` or
       `content_groups_service.regroup_custom(..., on_cpu=clip_text_on_cpu)`.
     - Save `ChatActionChange(kind="content_groups", before=..., after_hash=...)` and
       `result` (`summary`, `did_regroup`, `after_grouping_id`, `after_fingerprint`).
   - **Undo:**
     - Verify live `content_custom_configs` matches `after_fingerprint` (and when
       `did_regroup`, active `ContentGrouping.id` still matches `after_grouping_id`);
       otherwise refuse with 409 naming the hand edit.
     - Restore `before_config` first (or delete `content_custom_configs` if none existed).
     - When `did_regroup`: restore the prior active grouping (clear if none, re-run Auto if
       `auto`, re-run Custom if `custom`). If CLIP fails/is absent during Custom restore,
       keep the restored saved config and return a clear fallback `undo_summary`.
3. **Frontend (`ActionList.tsx`, `chats.ts`, `ChatPage.tsx`):**
   - Extend `stripBlocks` in `frontend/src/api/chats.ts` to hide `crucible-content-groups`
     fences (closed, unclosed, and partial trailing fence while streaming).
   - In `frontend/src/components/chat/ActionList.tsx`:
     - Handle `invalidates === "content_groups"` by invalidating
       `contentGroupKeys.summary(datasetId)` and `contentGroupKeys.customConfig(datasetId)`.
     - Add an **Edit groups…** button on finished (or pending) `update_content_groups` cards
       that opens `ContentGroupsModal` for the chat's dataset.
4. **Tests:**
   - Parser tests (forgiving forms, malformed corpus, linear-time long-space check, example
     ref resolution, foreign/missing ref drops, privacy gating).
   - End-to-end service/API tests: create batch, partial edit preserving untouched groups,
     pause/enable/remove, **Save only** vs **Save & Regroup**, stale config 409 after manual
     modal edit, Undo restoring saved config + empty/Auto/Custom active grouping, Undo
     refusal after manual edit, and Undo CLIP-unavailable fallback.

## Stage 5 — Model trials, E2E journeys, and documentation

1. **Model trials (`scripts/analyst_trials.py`):**
   - Add 4 trial conversations:
     - `clip-search`: find visual matches with `search_visual` and verify with `view_images`
       (using planted vectors on the coloured-square dataset).
     - `content-filter-combine`: intersect an active custom group with another filter via
       `count_images` (`content_group` + `content_typical` or caption/format filter) and
       cite the resulting `[[filter:N]]`.
     - `content-groups-create`: propose creating custom groups with phrases, exclude
       phrases, and `independent` mode in a `crucible-content-groups` block.
     - `content-groups-edit`: inspect saved groups with `breakdown(by="content")` and
       propose editing/pausing one while leaving another untouched.
   - Run against the previously tested models (Gemini 2.5 Flash, Qwen 3.8 / Qwen 4, Gemma 4
     12B) and record results in `docs/dev/analyst/trial-runs.md` and
     `docs/dev/analyst/trial-results.md`. Tune prompt wording if any 12B–35B model stumbles
     on syntax or tool choice.
2. **Playwright E2E journey (`frontend/e2e/`):**
   - Add `fake_llm.py` preset for `crucible-content-groups` and `search_visual`.
   - Verify torch-free flow with planted CLIP vectors: confirm **Save & Regroup**, confirm
     Gallery Content group filter shows the new groups, verify stale refusal after hand
     edit, verify **Undo** restores prior state, and verify the **CLIP text queries on CPU**
     setting persists in Settings → Analyst.
3. **Documentation & verification gates:**
   - Update dev docs (`docs/dev/analyst/content-groups.md`, `tool-registry.md`,
     `actions.md`, `action-card.md`, `chat-settings.md`, `trials.md`) and user docs
     (`docs/analyst-chat.md`, `docs/analyst-suggestions.md`, `docs/content-groups.md`,
     `docs/llm-providers.md`).
   - Retire this plan folder (`docs/dev/analyst-content-groups-plan/`) and remove it from
     `TRANSIENT_DIRS` in `scripts/check_docs.py`.
   - Run full `qa-smoke` (backend pytest, `ruff check backend`, `check_migrations.py`,
     frontend build + e2e typecheck + Playwright e2e) and `python scripts/check_docs.py`.
