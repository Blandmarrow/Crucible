# Analyst tool-loop limits, ordered browsing, and near-duplicate search

**Status: transient.** Created on branch `feat/analyst-tool-limits-and-near-dupes` on
2026-12-22. The directional rulings live in
[decision 25](../decisions/25-analyst-tool-limits-and-near-duplicates.md); this file holds
the stage-by-stage build plan and prod diagnosis so work can resume cleanly in the next
session. When this branch merges, move its durable rationale into the `docs/dev/analyst/`
topic files, `docs/dev/image-filters.md`, and end-user docs (`docs/analyst-chat.md`,
`docs/llm-providers.md`), then delete this folder.

## Why this work exists (prod diagnosis, 2026-12-22)

Testing the analyst on a ~10,000-image video-frame dataset (9,952 extracted video frames,
0 flagged by the 8-bit pHash scan, all images carrying pHash, CLIP, and DINO vectors) with
a local Qwen 4 35B-A3B model surfaced four compounding failures when asked to find unflagged
near-duplicates:

1. **Silent wrap-up failure and leaked `<tool_call>` XML:** `chat_runner.py` caps replies
   at `MAX_TOOL_ROUNDS = 4` (5 calls per round). On the 5th LLM call, `_execute` sends
   `tool_choice="none"` without telling the model it has hit the turn's tool limit. On
   `llama.cpp` / Strata, `tool_choice="none"` disables structured tool parsing, so the
   model emits raw `<tool_call><function=...>...</tool_call>` tags as plain text. Crucible
   sees non-empty text with zero parsed calls, marks the reply `complete`, and stops. On
   follow-up turns ("go on"), chat history omits past tool results and retains the leaked
   `<tool_call>` tags verbatim, eventually convincing the model that none of its earlier
   tool calls ever returned data and causing it to retract verified findings.
2. **No ordered browsing for video frames:** `analyst_tools._sample_page` (shared by
   `sample_captions` and `view_images`) has no `sort_by` option. Outside content-group
   filters, it always runs `stratified_page` over `(caption_token_count, Image.id)` and
   shuffles each stratum. On uncaptioned video frames, every page returns scrambled frames,
   forcing the model to try fetching all 13 pages of a 246-frame episode just to reconstruct
   shot order — exhausting `MAX_CALLS_PER_ROUND` (5) and `MAX_TOOL_ROUNDS` (4). In addition,
   `breakdown(by="video_frames")` emits no `[[filter:N]]` links even though `ToolFilter`
   refuses raw `source_video_id` and instructs the model to pass a filter number.
3. **`search` filter misses `Image.filename`:** `backend/routers/images.py::_apply_image_filters`
   matches `search` only against `Image.original_filename` and `Image.caption_text`, never
   `Image.filename`. Video frame extraction (`backend/routers/videos.py`) stores the source
   video filename in `original_filename` and the extracted frame name (`..._s0299_00.jpg`)
   in `filename`. Searching by frame or shot suffix (`s0292`, `_s029`) therefore returns
   zero rows — affecting both the gallery search bar and analyst filters (and renamed or
   renumbered images too).
4. **No fit-for-purpose near-duplicate tool:** `breakdown(by="duplicates")` reads only the
   existing 8-bit `is_duplicate` flag; `search_visual` uses dataset-wide CLIP z-scores built
   for broad visual concepts (~15% of the dataset even at `strict`); and `view_images` is
   hard-capped at 4 images per call / 8 per reply, making manual visual scanning of hundreds
   or thousands of frames impractical.

## Design principles

- **No artificial low caps on tool-loop limits:** users experimenting with stronger or
  larger-context local models should be able to raise limits freely, following the same
  philosophy as Token budgets (`1,000` to `2^31 - 1`) and History limits (`1,500` to
  `1,000,000` tokens). Use a minimum of `1` and a generous SQLite-safe ceiling (`10,000`).
- **Keep Crucible's analyst invariants intact:** every piece of dataset data still flows
  through `analyst_context.build_context` or `render_tool_result` with privacy gates
  enforced; actions still run only from confirmed `chat_actions` rows (`docs/dev/analyst.md`
  § Invariants).
- **Tune defaults from real multi-step trials:** pick initial working defaults now, then
  measure actual round/call/image counts on complex multi-step conversations in
  `scripts/analyst_trials.py` against local and remote models before finalizing defaults.

## Build stages

### Stage 1 — Configurable tool-loop limits and loop hardening

1. **Database & settings (`ThresholdSettings` + Alembic migration):**
   Add six integer columns (Local / free vs. Billed split, matching
   `analyst_local_history_chars` and `analyst_billed_history_chars`) with bounds
   `1..10_000`:
   - `analyst_local_max_tool_rounds` (initial default `12`) /
     `analyst_billed_max_tool_rounds` (initial default `4`)
   - `analyst_local_max_calls_per_round` (initial default `10`) /
     `analyst_billed_max_calls_per_round` (initial default `5`)
   - `analyst_local_max_images_per_reply` (initial default `16`) /
     `analyst_billed_max_images_per_reply` (initial default `8`)
   Update `backend/models/threshold_settings.py`, `backend/services/threshold_service.py`,
   and `backend/routers/settings.py` (`ThresholdsOut`, `ThresholdsUpdate`), and add a migration verified
   with `python scripts/check_migrations.py`.
2. **Wire limits into the send path (`chat_runner.py`, `analyst_context.py`, `analyst_tools.py`, `analyst_images.py`):**
   - Resolve the active `(max_tool_rounds, max_calls_per_round, max_images_per_reply)` once
     at send time from `provider_is_billed(provider)` and `thresholds`, and pass them into
     `build_context`, `_execute`, `_run_tools`, and `ToolCtx`.
   - **`view_images` per-call flexibility:** allow a single `view_images` call to request up
     to the reply's remaining `images_left` (rather than hard-rejecting past 4), while
     keeping a soft recommendation of 4–6 images per call in the tool description for best
     vision accuracy. Update `ImagesOut` on `/preview-context` to report the active reply
     limit cleanly.
   - **Safe context reservation:** in `analyst_context.build_context`, cap the upfront
     `view_images` reservation in `size_budgets` at `min(max_images_per_reply, 8) * IMAGE_CHARS`
     so setting a high image limit (e.g., 40 or 100) never starves normal chat history on
     smaller context windows.
   - **First-token timeout:** in `chat_runner._execute`, use
     `max(FIRST_TOKEN_S, cfg.timeout_s)` for the first-token wait so large local prompts and
     multi-image tool turns respect the provider's configured `Timeout`.
3. **Wrap-up round notice and raw `<tool_call>` leak guard (`chat_runner.py`):**
   - When `offer` flips to `False` (either `rnd >= max_tool_rounds` or
     `tool_chars >= sizing.tool_turn_chars`), append a concise wrap-up message before the
     `tool_choice="none"` call telling the model it has reached the tool limit for this
     turn, must not call more tools, and must answer now using the results already gathered
     (stating clearly what remains if unfinished).
   - Guard against models/servers that still emit raw `<tool_call>...</tool_call>` blocks
     as plain text on a wrap-up round: strip leaked raw tool-call XML from stored history /
     reply text (or detect and surface cleanly when no answer text remains, matching the
     `error_kind="tools"` handling) so unanswered raw tags never pollute later turns.
4. **Settings → Analyst UI (`frontend/src/components/settings/AnalystPanel.tsx`, `frontend/src/api/settings.ts`):**
   - Add one compact **Tool loop limits** section with two rows (**Local / free providers**
     and **Billed providers**) × three `NumberField` inputs (**Max tool rounds**, **Max calls
     per round**, **Max images per reply**) and a single **Save** button.
   - HelpTip notes that Crucible does not impose a low artificial cap so users can
     experiment, and reminds that billed providers still obey token budgets.
   - Invalidate `["chat-preview"]` on save so "What gets sent" updates immediately.

### Stage 2 — `search` filename fix and ordered browsing

1. **Fix `search` in `backend/routers/images.py::_apply_image_filters`:**
   - Match `Image.filename.ilike(term)` in addition to `Image.original_filename.ilike(term)`
     and `Image.caption_text.ilike(term)`.
   - Verify no regression in `test_image_select_all_scope.py` and add regression tests for
     video frames (where `original_filename` is the video name) and renamed images.
2. **Ordered paging (`sort_by` / `sort_order`) in `analyst_tools.py`:**
   - Add optional `sort_by` and `sort_order` (`"asc"` / `"desc"`) to `sample_captions` and
     `view_images` (and `_sample_page`):
     - `"filename"` (requires `file_names` privacy so ordering never leaks hidden names)
     - `"video_order"` (`source_video_id`, `source_timestamp_ms`, `source_shot_index`,
       `rowid`, nulls last — requires only `numbers`)
     - Score and metadata sorts (`aesthetic_score`, `blur_score`, `created_at`, etc. —
       requires only `numbers`)
   - Keep `stratified_page` as the default when `sort_by` is omitted (and content-group
     typicality when filtering a content group without an explicit `sort_by`).
3. **Compact ordered listing (`list_images` tool):**
   - Add a read-only `list_images` tool (needs `numbers` only; base filenames gated under
     `file_names`) that returns up to 50–100 images per page in the chosen `sort_by` order
     without caption text, showing `[[image:N]]`, optional base filename, video timestamp /
     shot index when present, and the sorted score column when sorting by a score.
   - Enables scanning an entire 246-frame episode in 3–5 compact calls instead of 13
     caption-heavy pages.
4. **Video filter links in `breakdown(by="video_frames")` (`analyst_breakdown.py`):**
   - When `chat_id` is present and a video has extracted frames (`count > 0`), number
     `{"source_video_id": video.id}` via `analyst_refs.number_filter` and include
     `[[filter:N]]` on that video's line (matching `by="content"` and `by="look_for"`).
   - Check privacy: video filenames remain under `file_names`, while `[[filter:N]]` works
     through `_stored_refusal` (`source_video_id` already requires `file_names`).

### Stage 3 — Read-only `find_near_duplicates` tool

1. **Tool contract (`analyst_tools.py` + helper service):**
   - Read-only tool over already-stored signals (`phash`, `clip_embedding`, `dino_embedding`,
     `source_video_id`, `source_timestamp_ms`, `source_shot_index`) — zero GPU work, CPU
     NumPy computation on the default executor (`run_in_executor(None, ...)`).
   - Needs `numbers` only (filenames gated under `file_names`; `filter_number` re-checked
     with `_stored_refusal`).
   - Arguments:
     - `filter_number`: optional `[[filter:N]]` to narrow candidates (e.g., one folder or
       video).
     - `mode`: `"auto"` (default), `"consecutive"` (adjacent video frames within a small
       step window of `window=1..5` frames ordered by video timestamp/shot), `"phash"`,
       `"clip"`, or `"dino"`.
     - `phash_max`: optional Hamming distance ceiling (default e.g. `14`, range `1..32`;
       wider than the 8-bit Technical duplicate scan).
     - `similarity_min`: optional cosine similarity floor (default e.g. `0.94` for CLIP /
       `0.90` for DINO, range `0.70..0.999`).
     - `include_flagged`: bool (default `False`, so it focuses on unflagged near-duplicates).
     - `limit`: number of top pairs/groups to return (default `15`, max `50`).
2. **Performance & scaling bounds:**
   - For `"consecutive"`, cost is linear O(N * window) — instant even at 100k frames.
   - For all-pairs similarity inside a scope, chunk matrix multiplications in float32 (or
     cap/warn cleanly if an unfiltered dataset is huge, suggesting a `filter_number` or
     `"consecutive"` mode) so RAM stays bounded and SQLite is read in one compact query.
3. **Output & workflow integration:**
   - Report signal coverage (`with_phash`, `with_clip`, `with_dino`, video frames), clear
     caveat that similarity scores are approximate and should be verified with
     `view_images`, and ranked pairs/groups with `[[image:N]]`, similarity/Hamming distance,
     and time delta (`dt`) when frames share a video.
   - Update `TOOLS_PROMPT` in `analyst_context.py` with a brief pointer so models know when
     to reach for `find_near_duplicates` and `list_images` instead of brute-forcing
     `search_visual` or `sample_captions`.
   - Cover all new tools and parameters in `test_analyst_tools.py`'s 256-combination privacy
     sentinel matrix.

### Stage 4 — Documentation and verification gates

- Note from `docs/dev/pending-splits.md`: `docs/dev/analyst/sending.md` and
  `docs/dev/analyst/trial-runs.md` are queued for splits before appending. Execute the split
  first if a stage appends to either file.
- Update topic docs (`docs/dev/analyst/tool-loop.md`, `docs/dev/analyst/tool-catalog.md`,
  `docs/dev/analyst/tool-registry.md`, `docs/dev/analyst/images.md`,
  `docs/dev/analyst/chat-settings.md`, `docs/dev/image-filters.md`) and user docs
  (`docs/analyst-chat.md`, `docs/llm-providers.md`), plus `docs/dev/analyst.md` if needed.
- Verification gates:
  - `python -m pytest backend/tests/ -q`
  - `python scripts/check_migrations.py`
  - `ruff check backend`
  - `python scripts/check_docs.py` (and `--self-test` if `check_docs.py` changed)
  - `cd frontend && npm run build && npm run typecheck:e2e && npx playwright test`

### Stage 5 — Complex multi-step model trials and default tuning

- Extend `scripts/analyst_trials.py` with complex multi-step conversations:
  - `near-dupes-video`: seed a synthetic video-frame subfolder containing unflagged
    near-duplicate frames (plus non-duplicate neighbours), ask the analyst to find unflagged
    near-duplicates, inspect candidates with `view_images`, and propose an `add_label`
    action on the confirmed ones.
  - `ordered-browse`: ask the analyst to inspect video frames in chronological order via
    `breakdown(by="video_frames")` + `list_images` / ordered `view_images` and report what
    changes across the sequence.
  - Optional stress conversation that legitimately requires >4 rounds and >8 images to
    measure real local model behavior.
- Run trials against real local models (Qwen 4 35B-A3B on Strata, Gemma 4 12B on LM Studio)
  and Gemini 2.5 Flash; log rounds used, peak calls per round, and images viewed per reply.
- Tune the initial Local and Billed defaults in `threshold_service.py` and
  `AnalystPanel.tsx` from the measured runs, and record results in
  `docs/dev/analyst/trial-runs.md`.

## Open questions to confirm during implementation

1. **Tool shape for ordered browsing:** confirm keeping both `sort_by` on
   `sample_captions`/`view_images` **and** a dedicated compact `list_images` tool (or
   whether keeping the tool count smaller is better for 12B models — Stage 5 trials will
   verify).
2. **`find_near_duplicates` `"auto"` defaults:** measure pHash Hamming distance vs. CLIP
   and DINO cosine thresholds on real video frames and non-video datasets so `"auto"` gives
   high-signal candidates with low noise.
3. **Final defaults for the 6 tool-loop settings:** settled after Stage 5's complex model
   trials.
