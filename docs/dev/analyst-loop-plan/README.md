# Analyst: reliable replies, image sets, and wider actions

**Status: transient.** Created on branch `feat/analyst-tool-limits-and-near-dupes` on
2026-12-22 and re-ordered the same day under
[decision 25](../decisions/25-analyst-tool-limits-and-near-duplicates.md)'s amendment. The
rulings live there; this file holds the diagnosis and 19 build steps, each with what it
needs, its safeguards and what counts as done. When the work is done, move its durable rationale into the `docs/dev/analyst/`
topic files, `docs/dev/image-filters.md` and the user docs (`docs/analyst-chat.md`,
`docs/llm-providers.md`), then delete this folder.

**The goal:** a user can ask for a set of images described in several steps ("the sharpest
200 in this folder, without the watermarked ones, at most 10 per episode"), see it in the
gallery, and act on it. The first version of this plan gave the analyst more tries and more
ways to look, but nothing it found could become a set to act on.

## What goes wrong today

### In real chats

Three chats on a dataset of about 10,000 video frames, with two local Qwen models:

- **Replies run out of rounds.** Of 18 replies that used tools, 9 reached
  `MAX_TOOL_ROUNDS` (4), and 6 of those ended in raw `<tool_call>` text instead of an answer.
  `_execute` sends the last round under `tool_choice="none"` without telling the model, and
  the server then stops parsing tool calls. The text is not empty, so the reply is stored as
  `complete`.
- **Later turns forget earlier lookups.** History carries reply text and no tool results. 24
  of 126 calls exactly repeated an earlier call in the same chat, and one chat ended with the
  model withdrawing true findings because it saw no results behind them.
- **It offers what it cannot do**: intersecting look-for results, moving images to a folder.
- **A bad action line vanishes.** `analyst_actions.store` skips it, and the page hides the
  block, so `set license: research-only` disappeared with no word to the user or the model.
- **A made-up number can later open the wrong images.** The model cited filters 8, 9 and 12
  before the chat had given them out. The chips are indexed by number alone
  (`frontend/src/components/chat/chatRefIndex.ts`), so once those numbers were issued, the
  old replies linked to unrelated filters.

### In the tools

- **One score per filter.** `ToolFilter` refuses `score_filters`, which `FilterSpec`, the
  gallery and `_apply_image_filters` all support.
- **A numbered filter cannot be narrowed or combined.** There is no and/or/not over filters,
  no top N, and no limit per group.
- **Matches are listed, not numbered as a set.** `search_visual` can match 1,500 images and
  give out 34 image numbers. An action line takes at most `MAX_SCOPE_IMAGES` (100) numbers,
  each written by the model.
- **Five actions take only a Health finding**: `score`, `move_to_rejects`,
  `delete_duplicate_copies`, `caption_uncaptioned` and `check_captions`.
- **`search` misses `Image.filename`.** `_apply_image_filters` matches `original_filename`
  and `caption_text`. An extracted frame keeps its video's name in `original_filename`, so
  searching for a frame name finds nothing, in the gallery too.
- **Frames cannot be read in order.** `_sample_page` shuffles caption-length strata.
- **A changed threshold re-flags nothing.** `PATCH /settings/thresholds` stores the number,
  and flags change only on a re-score. Health then shows the new number beside flags made
  with the old one.

A desk check of 16 complex requests against the real schemas (no live model) found none that
fully works and 7 that are impossible.

### Near-duplicates, measured

Measured 2026-12-22 on 9,154 extracted frames of one show that the 8-bit duplicate scan had
already been run on, comparing stored CLIP image vectors for every pair within a video:

| Signal | Pairs |
|---|---|
| CLIP cosine at least 0.96 | 507, in 369 groups with 451 images beyond one per group |
| … of those, pHash distance at most 14 | 171 |
| … of those, more than 5 frames apart | 104 |
| CLIP cosine at least 0.94 | 1,352, in 696 groups, the largest 18 images |

Eight random pairs per band, judged by eye: all 16 at 0.96 and above were near-duplicates,
0.94 to 0.96 was mixed, and 0.90 to 0.94 were different pictures. So:

- **Compare CLIP image vectors across the whole video**, not neighbours only and not pHash
  alone: either would miss many real pairs. The comparison is about 1.6 million pairs here,
  seconds on the CPU.
- **Every frame was the only one from its shot**, so "at most N per shot" does nothing on
  such a dataset. A limit has to work per group of near-duplicates, folder or video.
- It is one show and a small sample. 0.96 is a starting value, not a settled default.

## Design principles

- **Crucible does the set work.** The model names filters and rules; it never copies long
  lists of image numbers.
- **The analyst works in its own space, and the gallery changes only on a click.** Its
  filters live in the chat as `[[filter:N]]`. A set may hold what no gallery filter can say,
  and the gallery needs only one new key to show it, never a copy of its filter panel.
- **A live filter where one can say it, a set only where none can.** A filter fills the
  gallery's own controls, so the user can edit it, and it follows later changes.
- **Keep the analyst's invariants** (`docs/dev/analyst.md` § Invariants): dataset data goes
  only through `build_context` or `render_tool_result`, and actions run only from confirmed
  `chat_actions` rows.
- **Fail closed.** A missing set, a stale number or an unknown key selects nothing or is
  refused with a reason. It never falls back to the whole dataset.
- **No artificial low caps** on the loop limits: a minimum of 1 and a ceiling of 10,000.
- **Hold the tool count down.** With every category on, all 13 tool schemas come to
  21,632 characters (roughly 5,400 tokens) on every request, with the filter schema (7,002
  characters) sent once (on `count_images`, after Step 8 dropped `sample_captions`'s inline
  `filter`).

## How to work through the steps

- **One step is about one session and one PR.** Past analyst PRs of this kind added about 500
  to 1,800 lines. If a step grows past that, split it here and tick the finished half.
- **Each step branches from `main`** once the one before is merged. This folder stays on
  `main` until step 16. Merging is the user's call, as always.
- **At the end of a step**, in its own PR: tick its box, note anything the next step must
  know under it, and point the roadmap's "Next session" at the next step only.
- **Safeguards are requirements.** A step is not done while one is unmet.
- **Good places to stop:** after steps 7, 9, 12 and 14 the feature is complete as it stands.

| Step | What | Size | Needs |
|---|---|---|---|
| 0 | Merge this plan; doc splits | S | |
| 1 | New trial conversations and the "before" run | M, GPU | 0 |
| 2 | Loop reliability | M | 1 |
| 3 | Memory and feedback | M | 1 |
| 4 | Loop limits as settings, and an "after" run | M, GPU | 2 |
| 4b | Image filters into a service, tested before and after, and an import guard | M | |
| 5 | Better filters, and an "after" run | M, GPU | 1, 4b |
| 6 | Set storage and the gallery chip | L | 5 |
| 7 | `find_near_duplicates` | M, GPU | 6 |
| 8 | `make_set`, and an "after" run | L, GPU | 5, 6 |
| 9 | "Back to my filters" | S | |
| 10 | Existing actions on any filter | M | 3 |
| 11 | `move_to_folder` | M | 3 |
| 12 | `recaption` | L | 3 |
| 13 | Counts per group | M | 5 |
| 14 | Ordered browsing | M | 5 |
| 15 | Re-flag from stored scores | M | |
| 15b | Faster custom content groups | M, GPU | |
| 16 | Threshold suggestions; close the plan | S | 3, 15, 15b |

Sizes are estimates: S under about 500 added lines, M up to about 1,200, L up to about 1,800.
A step whose needs are met may be taken early; step 9 fits any gap.

## Steps

### [x] Step 0 — Merge the plan and split the full docs

1. Open a PR for this branch's docs and merge it, so every step can branch from `main`.
2. In a fresh session, carry out the queued splits of `docs/dev/analyst/sending.md`,
   `docs/dev/analyst/trial-runs.md` and `docs/dev/analyst/actions.md`
   (`docs/dev/pending-splits.md`). Steps 1 to 4 add to all three.

**Done when** the plan is on `main`, the three files are under budget and
`python scripts/check_docs.py` has no FAIL.

*Completed 2026-12-22:* plan merged to `main` (`3cb24e7a`); splits executed on
`docs/analyst-step-0-splits` (`sending.md` 2,021w + `context-window.md` 974w + `budgets.md`
952w; `trial-runs.md` 946w + `trial-runs-m12.md` 2,741w; `actions.md` 2,070w +
`action-lifecycle.md` 1,640w). Step 1 (`scripts/analyst_trials.py` additions and the
"before" baseline run) is next.

### [x] Step 1 — Trial conversations and the "before" run

Ordinary tests do not show a model getting worse at choosing tools, so there must be a result
from before the first code change.

1. Add these to `scripts/analyst_trials.py`. Several cannot pass yet; the "before" run records
   that. Seed them lazily, so earlier conversations still see the same dataset.
   - `go-on`: a task cut off by the round limit, then "go on"; passes without repeating its
     lookups or copying the digest line.
   - `near-dupes-video`: a folder with unflagged near-duplicates and look-alikes; ends in an
     `add_label` card on the extras.
   - `build-a-set`: two scores, one exclusion, top N per folder; ends in a card on the set.
   - `look-for-combine`: yes on one phrase and no on two, with some images never asked.
   - `ordered-browse`: frames in time order.
2. Log rounds, peak calls per round, images per reply, and replies holding a leaked tag.
3. Run on Qwen 4 35B-A3B and Gemma 4 12B locally, and Gemini 2.5 Flash. Time one short request
   first, and agree the run with the user, since production shares the GPU.
4. Try `tool_choice="auto"` on the wrap-up round against the local servers, refusing its calls
   once. The answer decides step 2's design.

**Done when** the results are in the trial-run docs, with the wrap-up finding noted here.

*Completed 2026-12-22* on `feat/analyst-step-1-trials`: added the 5 lazily seeded
conversations, `ReplyMetrics` (`rounds`, `peak_calls_per_round`, `images_in_reply`,
`leaked_tag`), `--probe-wrapup`, and offline tests (`backend/tests/test_analyst_trials.py`).
Full 38-conversation "before" baseline recorded in `docs/dev/analyst/trial-runs-2026-12.md` (Qwen 4
35B-A3B Q8 30/38 with 4/40 leaked replies; Gemma 4 12B 24/38 with 4/40 leaked replies;
Gemini 2.5 Flash 30/38 with 3 transient 503s and 0/40 leaked replies; 0/5 on the new
conversations across all three models). **Wrap-up finding for Step 2:** on both Strata
(Qwen 4) and LM Studio (Gemma 4), `tool_choice="none"` disables server tool-call parsing and
leaks raw tags (`<tool_call>…` and `<|tool_call>…<tool_call|>`), whereas sending the wrap-up
`user` notice after `tool` works on both engines and keeping `tool_choice="auto"` captures
any stubborn tool call cleanly (0 leaked chars) and recovers after one refusal. Step 2 should
therefore use the wrap-up notice + `tool_choice="auto"` with a single tool-refusal fallback,
plus keep the stream leak guard on every round (Qwen 4 also leaked `<tool_call>` on round 1
of `edit-replace`) covering both `<tool_call` and `<|tool_call` / `<|call:`. Also note for
Step 4: in `go-on`, `compare_snapshot` counts `1 caption changed` among 4 modified images
without naming which single image changed its caption; confirm whether `go-on` step 2 should
target a named file or `compare_snapshot` should name caption-changed examples.

### [x] Step 2 — Loop reliability

1. **Wrap-up notice.** When tools have been used and `offer` turns False, tell the model it
   has reached this turn's tool limit, which limit, and to answer from what it has. If
   pictures were just sent, put the notice in that same user message: strict chat templates
   refuse two user messages in a row.
2. **Leak guard.** Hold back streamed text from a possible `<tool_call` start, on every
   round and not only the last, and drop a complete block. Clean before `_execute`'s
   empty-answer test, so a reply that was only tags ends as `error_kind="tools"`. `_history`
   cleans old rows as it reads them, before its "has content" test; no migration.
3. **Window check.** Before each round, compare the grown request with the known window, and
   lower the images still allowed to what fits.
4. **First-token wait** becomes `max(FIRST_TOKEN_S, cfg.timeout_s)`.

**Safeguards**

- The guard matches the exact tag only. Test tags split across stream pieces, a block that
  never closes, and a reply that writes about `<tool_call>` in prose or a code block.
- `TOOL_RESULT_MIN_CHARS` times the calls in a round must not pass the turn's cap.

**Done when** no path stores a raw tag as an answer, in tests against `fake_llm`.

*Completed 2026-12-22* on `feat/analyst-step-2-loop-reliability`: added
`backend/services/tool_leak_guard.py` (`ToolCallLeakFilter` + `strip_leaked_tool_calls`,
linear-time, Markdown fence/inline-backtick aware, covering `<tool_call>`, `<|tool_call>`,
and `<|call:` with payload confirmation so prose passes through, logging a `WARNING` with
chat id, model, round, and count when blocks are stripped); switched wrap-up in
`chat_runner._execute` to a notice appended to the trailing `tool` message (or merged into
`view_images`'s `user` message when present, keeping strict `assistant → tool → assistant`
role order) + `tool_choice="auto"` with single `WRAPUP_REFUSAL` fallback when the wrap-up
round wrote no text; added pre-round `images_fitting_window` (reserving at most 4,000 tokens
of `max_tokens`, with honest context-window messages in `_view_images` via
`ToolCtx.images_window_capped`); enforced remaining turn characters per call in `_run_tools`
so executed results never pass `sizing.tool_turn_chars`; added `first_token_limit(cfg)` =
`max(FIRST_TOKEN_S, cfg.timeout_s)` for both chat sends (`_execute`) and probes
(`probe_round.round_trip`); and cleaned stored assistant rows in `_history` and
`_attachments` before their non-empty checks. Note for Step 4: `_execute` now reads
`first_token_limit(cfg)` and `images_fitting_window(...)`, so Step 4 only needs to pass the
per-send `Sizing` loop limits (`max_tool_rounds`, `max_calls_per_round`,
`max_images_per_reply`) into those same sites.

### [x] Step 3 — Memory and feedback

1. **Digest of past tool calls.** Under each past reply that used tools, `_history` adds one
   line: each tool's name and the filter numbers and counts it returned. The line is a pure
   function of the stored rows, so the prompt cache still matches.
2. **Feedback on actions.** Store why a line was dropped and show it under the reply ("1
   suggestion could not be used: unknown action"). The next context lists past actions with
   their state and counts.
3. **Numbers resolve as of the reply.** A chip links only to a number issued by the time its
   reply finished. The next context names any number the reply made up.

**Safeguards**

- The digest never carries arguments: `count_images` with label names records only the
  `numbers` category, so a digest of its arguments would leak them once Tags is off. A
  withheld reply gets no digest.
- An action's outcome names a label or a folder only while its category is on.

**Done when** a dropped line, a finished action and a made-up number each reach both the user
and the next request, in tests.

*Completed 2026-12-22* on `feat/analyst-step-3-memory-feedback`: added Alembic migration
`b7e3f1a9c4d2` (`dropped_actions`, `invalid_refs`, `refs_ceiling` nullable JSON columns on
`chat_messages`); added pure `format_tool_digest` (`[Tools used: ...]`, capped at 600 chars,
never reading `ChatToolCall.arguments`, and scanning `<dataset-data>` lines only through
strictly anchored `[[image:N]]`/`[[filter:N]]` patterns for `get_image` and `breakdown`,
omitted on withheld replies) and `_format_reply_feedback` (`[Crucible note: ...]`) in
`analyst_context._history`, plus updated `TOOLS_PROMPT` so models use the digest without
echoing it; added `_past_actions_section` (`## Actions in this chat`, placed with
`## Look-for runs in this chat` at the end of `parts.data` inside `<dataset-data>`,
privacy-gating label/tag names on `tags`, subfolders on `file_names`, caption edits on
`captions`, and content-group details on `identity`, hiding all model-written arguments,
look-for phrases, and summaries when the parent reply is withheld, carrying `_sent_then(msg)`
into `manifest.history_categories` whenever any is shown, and batch-loading handed-on job
status); added linear-time `parse_with_dropped` in `analyst_actions.py` and
`parse_and_prepare_with_dropped` in `analyst_content_groups.py` recording privacy-safe fixed
drop reasons and `partial: true` adjustment notices for skipped image numbers; added
`chat_runner._record_ref_state` in `_finish`, `_finish_failed`, and `mark_interrupted`
recording committed `refs_ceiling` and prose `invalid_refs` (excluding suggestion blocks);
updated `ChatMarkdown.tsx` to gate `[[image:N]]`/`[[filter:N]]` chips on `refsCeiling` and
`MessageList.tsx` to render `chat-dropped-actions` and `chat-invalid-refs` notices. Note for
Step 4: `[Tools used: ...]` matches `scripts/analyst_trials.py::DIGEST_ECHO_RE` directly, so
Step 4's trial re-run exercises Steps 2–3 together (`go-on` no-repeat + no-digest-echo checks).

### [x] Step 4 — Loop limits as settings

1. Six `ThresholdSettings` columns, bounds 1 to 10,000: `analyst_local_max_tool_rounds` (12),
   `analyst_local_max_calls_per_round` (10), `analyst_local_max_images_per_reply` (16), and
   the `analyst_billed_…` three at today's 4, 5 and 8.
2. Resolve them once per send and carry them on `Sizing`, which already reaches `_execute`.
   `view_images`' schema and `ViewImagesArgs` fix `VIEW_PER_CALL` at import, so both need the
   per-send value; one call may use all the images left. Reserve at most 8 images up front.
3. The limits also appear in `backend/routers/chats.py`, `backend/schemas/chat.py`,
   `frontend/src/api/chats.ts`, `ContextDialog.tsx` and `SettingsPage.tsx`'s defaults.
4. **Settings → Analyst** gets one "Tool loop limits" section, two rows by three fields. It
   shows the character cap too, since four full-size results use up a turn whatever the
   round limit says (`Sizing.tool_result_chars` is a quarter of `tool_turn_chars`).
   Saving invalidates `["chat-preview"]`.
5. **Run the trials again** and compare with step 1. This covers steps 2 to 4.

**Safeguard:** billed defaults do not change.

**Done when** `go-on` passes on the local models and no older conversation got worse.

*Completed 2026-12-23* on `feat/analyst-step-4-loop-limits`: added migration `c4e8a2f1b9d6`
(six `ThresholdSettings` integer columns, bounds `1..10,000`, local `12/10/16` vs. billed
`4/5/8`), `analyst_context.resolve_loop_limits`, per-send `Sizing` loop limits and
`ContextManifest` reporting (`max_tool_rounds`, `max_calls_per_round`,
`max_images_per_reply`), dynamic per-send `view_images` schema (`tool_specs(..., max_images=)`)
and Pydantic validation-context `ViewImagesArgs` (one call uses up to all remaining images;
omitted `limit` defaults to `min(4, max_images)`; upfront context reservation capped at
`VIEW_RESERVE_MAX_IMAGES = 8`), `compare_snapshot` changed-file examples gated on
`file_names`, **Settings → Analyst → Tool loop limits** (`ToolLoopLimits` two rows × three
fields with live character/token cap readouts invalidating `["chat-preview"]`), and
`ContextDialog` loop-limit readouts. Steps 2–4 trial sweep recorded in
`docs/dev/analyst/trial-runs-2026-12.md` (Qwen 4 35B-A3B Q8 `35/38` with `33/33` existing and `2/5`
new; Gemma 4 12B `28/38` with `28/33` existing; Gemini 2.5 Flash `31/38` with `31/33`
existing; `0/120` leaked replies across all three models; note that all three models
occasionally echoed `[Tools used: ...]` from assistant history turns — follow-up fixed on
the same branch by moving the tool digest and reply feedback to the top of the next `user`
turn and removing the literal bracket patterns from `TOOLS_PROMPT`). Next is Step 4b
(move image filter/ordering helpers out of `backend/routers/images.py` into a new
image_filters service module with an import-guard test).

### [x] Step 4b — Image filters into a service

Five analyst and content-group services import the gallery's filter code from
`backend/routers/images.py`, inside functions. Steps 5, 6 and 14 all change or reuse that code,
so it moves first. No behaviour changes.

1. **Move to a new service module** (`image_filters.py` in `backend/services/`):
   `_apply_image_filters`, `_apply_image_ordering`, `_ordered_ids_query`, `_page_ids_query`,
   the score and sort field sets, `_ROWID` and `SELECT_ALL_ID_CAP`. The router and the services
   import them from there. `_apply_bulk_filters` stays: M8's stage 8 owns it
   ([cleanup-plan](../cleanup-plan/README.md)).
2. **Add a guard test** that reads the imports in `backend/services/`, `backend/workers/` and
   `backend/ml/`, including those inside functions, and fails on a new import of
   `backend.routers`. It lists what is still allowed after the move, by file and router:
   `analyst_actions`, `caption_setup`, `job_retry` and `run_service`, which mostly start jobs
   through the routers, and `label_service`, for `guard_batch_datasets`. An entry no longer
   needed also fails, so the list can only shrink. Moving what those five use is not part of
   this step.

**Safeguards**

- **`SELECT_ALL_ID_CAP` is read through its module, never imported by name.** Tests patch it on
  the router today. After the move they must patch the new module, or the patch does nothing
  and the test may still pass.
- `content_groups_service` keeps its import inside the function, since the new module imports
  that service for `group_filter` and `rank_subquery`.
- Update the names in `backend/scripts/bench_scaling.py`, the comments in
  `backend/schemas/health.py` and `frontend/src/utils/filterLink.ts`, and the topic docs, starting
  with `docs/dev/image-filters.md`.
- The held `feat/m4-rating-port` branch adds a rating filter and sort to the moved code. Add a
  line to the roadmap's M4 list saying where they now go.

**Testing (required by the user, 2026-12-22):** everything the move touches, or could touch, is
tested before and after it. Passing the existing suite is not enough. When this was written, 11
fields of `ImageFilterParams` were named in one backend test file or none (`ar_*`,
`detection_score_*`, `mask_coverage_*`, `detection_count_*`, `caption_words_*`,
`caption_tokens_max`), and the branch for an unknown or malformed `score_filters` had no test.

1. **Fill the gaps first, in their own commit, before any code moves.** Every field gets a test
   that checks which images come back, and one test fails when a new field has none. Those tests
   go through HTTP, so they need no edit when the code moves.
2. **Prove the queries are identical.** Compile the statement and its bound values on `main` and
   on the branch, for every field alone, a set of combinations, and every sort in both
   directions. They must match exactly, as must every refusal's status and message.
3. **Test every caller**, not only the moved functions: the image list, count and select-all
   routes; bulk edits and label assignment at the select-all limit; the analyst's
   `_filtered`, `_filter_ids`, `_cap`, `_sample_ids`, `_captions`, `_filter_attachments`,
   `_sample_page` and `_count_images`; and content groups' `_read_filtered_vectors`. A caller with
   no test gets one in the first commit.
4. **Prove each patched limit still bites:** with the patch taken out, the test must fail.
5. **Import each touched module alone in a fresh process**, so a new import loop cannot hide
   behind the order the suite loads things in.
6. **Compare real data:** on a copy of a real database, the counts and the ordered ids for a
   list of filters and sorts are the same before and after, and the slowest are no slower.
7. **Run every gate below, end-to-end tests included**, then the Windows job by hand on the
   branch, since a PR does not run it.

If any comparison differs, stop and explain it. Do not update the expected result to match.

**Done when** all seven pass and their results are in the PR, existing tests changed only in
imports and patch targets, and the guard fails on a seeded import.

*Completed 2026-12-23* on `refactor/analyst-step-4b-image-filters`: Commit 1 (`db5609d1`)
filled all 44 `ImageFilterParams` HTTP tests, malformed/unknown `score_filters` branches, a
new-field coverage guard, and all 9 non-router caller tests in
`backend/tests/test_image_filters_coverage.py`. Commit 2 (`ce09883f`) extracted
`_apply_image_filters`, `_apply_image_ordering`, `_ordered_ids_query`, `_page_ids_query`,
`_ALLOWED_SCORE_FIELDS`, `_ALLOWED_SORT_FIELDS`, `_NULLS_LAST_SORT_FIELDS`, `_ROWID`, and
`SELECT_ALL_ID_CAP` into `backend/services/image_filters.py` (with lazy `look_for_service`
and `content_groups_service` imports to stay off the `look_for_service` → `chat_runner`
cycle, and `SELECT_ALL_ID_CAP` always read through the module), repointed routers, services,
`bench_scaling.py`, comments, topic docs, M4's roadmap note, and existing test imports/patch
targets, and added `backend/tests/test_router_import_guard.py` (AST router-import guard +
11 fresh-process isolated module import tests). Verified 0 SQL/bound-param/400-refusal diffs
(61 filter shapes, 48 sort queries, 12 refusals), 60/60 identical counts & ordered IDs with
no slowdown on a copy of `dataset_manager.db`, 5/5 `SELECT_ALL_ID_CAP` patches biting, live
guard failure on a seeded import, `pytest backend/tests/ -q` (3,438 passed, 17 skipped),
`npm run build`, `npm run typecheck:e2e`, `npx playwright test` (356 passed), `check_docs.py`,
and `check_migrations.py`. Note for Step 5: `test_image_filters_coverage.py` checks every
`ImageFilterParams` field, so any new filter field added in Step 5/6 must join its HTTP cases
and `TESTED_FILTER_FIELDS`; `backend/services/image_filters.py` is now the single home for
`search` and filter/ordering edits.

### [x] Step 5 — Better filters

1. **Narrow a numbered filter:** `count_images` takes `filter_number` with `filter`, and both
   must hold. Two different values for one key are refused, naming the key.
2. **Several scores:** a flat list of `{field, min, max}`, turned into `score_filters`.
3. **Number the look-for "no" answers** as well as the "yes" ones.
4. **`search` also matches `Image.filename`.**
5. **Run the trials again.**

**Safeguards**

- Run `_stored_refusal` on the base filter as well as the new one.
- The `search` change reaches the gallery's search bar, so "select all" after a search can
  hold more images than before. Say so in the release notes, and test video frames, renamed
  images and `test_image_select_all_scope.py`.

**Done when** two scores, a folder and a look-for answer combine in one `[[filter:N]]` that
opens in the gallery.

*Completed 2026-12-23* on `feat/analyst-step-5-better-filters`: added `Image.filename.ilike`
to `image_filters._apply_image_filters`'s `search` clause; added `ScoreBound` and
`ToolFilter.scores` (resolved into canonical, deduplicated `score_filters` JSON, up to
`MAX_SCORE_FILTERS = 20`); added `_merge_filters` and optional `filter_number` on
`CountImagesArgs` / `_count_images` (enforcing `_stored_refusal` on both base and merged
specs, `_filter_refusal` on `filter`, implicit-vs-explicit `score_field` and null-vs-bound
guards, disjoint-field `score_filters` merging, and key-only conflict refusals), plus a
nesting hint in `_validation_message` when `ToolFilter` keys are passed at the top level of
`count_images` or `sample_captions`; numbered look-for `"no"` answers alongside `"yes"`
answers in both `analyst_context._look_for_lines` (preserving preview `peek_filter` `ahead`
parity) and `analyst_breakdown.breakdown(by="look_for")`, updating `_DIGEST_LF_TAIL_RE` so
tool digests capture both yeses and noes without reading phrases; added unit, HTTP,
256-combo privacy sentinel, and Playwright E2E coverage (including `[[fake:narrow-filter]]`
opening a combined look-for-no + subfolder + two-score `[[filter:N]]` in the gallery and
searching a renamed `Image.filename`); and added lazily seeded `narrow-filter` to
`scripts/analyst_trials.py` (3/3 standalone across Qwen 4 Q8, Gemma 4 12B, Gemini 2.5 Flash;
full 39-conversation sweep: Qwen 4 Q8 `36/39` [33/33 existing, 1/1 `narrow-filter`], Gemma 4
12B `32/39` [32/33 existing], Gemini 2.5 Flash `31/39` [1/1 `narrow-filter`], `0/123` leaked
replies). **Release-notes reminder:** note that gallery search now also matches `Image.filename`
(renamed images and extracted video frames), so "select all" after a search can include more
images than before. Next is Step 6 (set storage and the gallery chip).

### [x] Step 6 — Set storage and the gallery chip

1. **Storage:** a set (chat, dataset, how it was made, the privacy categories it came from)
   and its members (image, group, `keep` or `extra`, score, rank). `chat_refs` is not the
   place for up to 20,000 ids.
2. **Filter keys** `image_set` and `image_set_part`, modelled on `look_for_run` and
   `look_for_answer` (`look_for_service.answer_filter`). A set is then an ordinary
   `[[filter:N]]`, so gallery links, `view_images`, `search_visual` and actions take it.
   Touch points: `ImageFilterParams`, `FilterSpec` and its parity tests,
   `_apply_image_filters`, `analyst_refs` (`canonicalize_filter`, `describe_filter`,
   `check_attachable_filter`), `filterLink.ts`, `frontend/src/api/images.ts`.
3. **A set says how it was made.** Store the recipe (the filters combined, the ranking, the
   limits) and show it in Crucible's words on the chat chip and the gallery chip. Normal
   gallery filters still narrow a set further.
4. **`search_visual` numbers its whole match** as a set, the first tool to make one.

**Safeguards**

- **Privacy:** `_stored_refusal` reads a spec's keys, and an opaque set id would hide that a
  set came from a caption search. Check the set's stored categories on every use, taking in
  those of the filters it was made from.
- **The recipe's words follow the privacy rules.** The user's chip names folders and labels;
  the model's copy leaves out a name whose category is off, as `describe_filter` does now.
- **A set that is gone matches nothing**, in the query, the link and an action, and its chip
  says so. Every read ties the set to its dataset, as `answer_filter` does.
- **A set is fixed; a filter is live.** The chip and the tool's result say which.
- Delete a chat's sets with the chat, and test the migration on a copy of a real database.

**Done when** a visual search's whole match opens in the gallery and takes `add_label`.

*Completed 2026-12-23* on `feat/analyst-step-6-image-sets`: added `ChatImageSet`
(`chat_image_sets`) and `ChatImageSetMember` (`chat_image_set_members`, PK `(set_id, image_id)`,
no FK to `images`, indexes on `(image_id)`, `(set_id, rank)`, `(set_id, part, rank)`, cascading
on chat and dataset delete) in migration `d8f2a6c4e1b9` (tested on a copy of a real DB);
added `backend/services/image_set_service.py` (`create_set` with 500-row chunked inserts,
`set_filter`, `rank_subquery`, `spec_query_privacy_categories`, `get_sets_recursive`,
`describe_set`); wired `image_set` and `image_set_part` (`"keep"` / `"extra"`, omitted = all)
through `ImageFilterParams`, `FilterSpec`, `image_filters._apply_image_filters`,
`analyst_refs` (`canonicalize_filter`, `describe_filter`, `describe_filter_for_db`,
`describe_filter_for_model`, `describe_filter_for_privacy`, `attached_filter_categories`,
`missing_filter_target`, `check_attachable_filter`, `chat_refs`), `filterLink.ts`, and
`frontend/src/api/images.ts`; made `_stored_refusal` async to check stored
`ChatImageSet.privacy_categories` transitively across nested sets; updated `_search_visual`
to store and number its full match as a fixed set `[[filter:N]]` (also recorded in
`format_tool_digest`), `_sample_page` to walk sets in `rank` order, `count_images` to state
live filter vs. fixed set, and action cards (`analyst_actions`, `analyst_caption_edits`) to
render DB-resolved set recipes and mark deleted sets stale; added
`GET /datasets/{dataset_id}/image-sets/{set_id}` (`exists=False` when deleted) so
`GalleryPage.tsx` renders Crucible's live fixed-set recipe chip and immediately flips to
`Fixed set · gone (matches nothing)` when a chat is deleted (`ChatPage.tsx` invalidates
`["image-set", datasetId]` and `["images", datasetId]`); updated `FilterRefChip` for
`is_set`/`gone`; and added `backend/tests/test_image_sets.py` (including a 256-combo privacy
matrix and query-plan guard) plus `frontend/e2e/chat-image-sets.spec.ts`. Next is Step 7
(`find_near_duplicates`).

### [x] Step 7 — `find_near_duplicates`

Read-only, on the CPU, over stored vectors. It needs sets and not `make_set`, so it comes
first: this is the request that started the plan.

1. Compare CLIP image vectors for every pair within a video; images that are not frames are
   compared within the scope given, in chunks. Arguments: `filter_number`, `similarity_min`
   (starting at 0.96), `include_flagged` (default false). pHash is reported beside each pair,
   not used as the gate. DINO waits until it is measured.
2. Return sets, not pairs: "369 groups, 451 extras: `[[filter:7]]`; all members:
   `[[filter:8]]`", then a few sample groups to check with `view_images`. The kept image is
   the group's sharpest (`blur_score`), then its earliest.
3. Report how many images have no vector, and mention `duplicate_threshold` as the
   dataset-wide alternative.
4. Look at sample pairs on a second show and on a dataset that is not video frames before
   settling the default. Then run `near-dupes-video`.

**Safeguard:** groups made by chaining can drift. Show the largest group's size, and test a
chain whose ends are not alike.

**Done when** "find near-duplicates in this folder and give me a filter" ends in a gallery
link and a label card, on a copy of a real dataset.

*Completed 2026-12-23* on `feat/analyst-step-7-near-duplicates`: added pure-NumPy CPU
service `backend/services/near_duplicate_service.py` (chunked `BLOCK_SIZE = 1024` float32
matmul on default CPU executor, `MAX_POOL_SIZE = 25_000` per-bucket cap, iterative
Union-Find, exact intra-group `min_pair_cos` chaining-drift diagnostics, advisory pHash
Hamming distance via `technical_scorer.POPCNT`, and per-user-approval additions
`across_videos: bool = False` and `keep_by: blur_score | aesthetic_score | resolution | earliest`
with mixed `aesthetic_model` warning); registered `find_near_duplicates` in
`backend/services/analyst_tools.py` storing one `ChatImageSet` (`kind="near_duplicates"`,
`part="keep"|"extra"`) and numbering both extras (`image_set_part="extra"`) and all-members
fixed sets (with transitive `privacy_categories` and `file_names`-gated labels), updated
`image_set_service.describe_set`, `analyst_context.py` (`TOOLS_PROMPT` + tool digest),
`frontend/src/components/chat/ToolCalls.tsx`, and `fake_llm.py` (`[[fake:near-dupes]]`);
added `backend/tests/test_near_duplicates.py`, 256-combo privacy matrix coverage in
`test_analyst_tools.py`, and Playwright E2E coverage in
`frontend/e2e/chat-image-sets.spec.ts`. Read-only calibration on `Anime-2000s` (9,952
frames across 33 videos: `0.06 s` within-video, `0.22 s` across-videos; 8/8 true
near-dups at `>= 0.96` with `max_group = 6`, mixed and `max_group = 16–18` at `0.95`) and
`test2` (804 non-video images: 3 groups / 0 drift at `0.96`, 0/5 true near-dups in
`[0.95, 0.96)`) settled `0.96` as the default. All three trial models passed
`near-dupes-video` (**3/3**, `0` leaked tags: Qwen 4 35B-A3B Q8 `8.4 s` / 2 rounds, Gemma 4
12B `9.3 s` / 3 rounds, Gemini 2.5 Flash `8.1 s` / 3 rounds), and Gemini 2.5 Flash passed
the throwaway `Anime-2000s` subfolder smoke check (`20` groups / `26` extras, `0` errors).
Next is Step 8 (`make_set`).

### [x] Step 8 — `make_set`

1. **One flat tool:** `all_of`, `any_of` and `none_of` over filter numbers, with no nesting;
   then optionally `rank_by` (one to three scores, averaged by percentile) or `random`,
   `take` (a count or a percentage) and `per` (folder, video, label, content group). When the
   request is only an "and" that one `FilterSpec` can hold, return that filter, not a set.
2. **Point to it:** step 5's refusal of two values for one key now names this tool.
3. **Send the filter schema once.** `sample_captions` keeps `finding_id` and `filter_number`
   and drops its inline `filter`, if trials show small models cope with the extra call.
4. **Run the trials again.**

**Safeguards**

- **"Not" over a look-for run means "answered no".** A trial asks 25 images, so "did not
  answer yes" would let in everything never asked. Leave unanswered images out of such a
  result and say how many.
- Ranking by aesthetic score over images scored by two models gives a warning. Images with no
  value for `rank_by` are left out and counted.

**Done when** `build-a-set` and `look-for-combine` pass, and no older conversation got worse.

*Completed 2026-12-23* on `feat/analyst-step-8-make-set`: added
`backend/services/make_set_service.py` (pure service with chunked DB reads, `(∩ all_of) ∩ (∪ any_of) \ (∪ none_of)` set algebra, order-independent look-for `"not"` safeguard keeping only opposite answers while counting unanswered/failed/out-of-run images across both direct look-for filters and nested `image_set` recipes via `get_sets_recursive` + `collect_recipe_specs`, 1–3 score midrank percentile averaging with raw-score then `rowid` tie-breaks, mixed `aesthetic_model` warning and missing-score counts, deterministic SHA-1 `random` shuffle, single-source `image_set`/`content_group` rank preservation across positive filters, nearest-integer half-up `take_percent` and `take` slicing, and `per` folder/video/label/content_group capping with overlapping-group deduplication and over-cap detection); upgraded `image_set_service.describe_set` (plus `describe_set_brief`) and `analyst_refs.py` (2-level nested set depth cap, 500-char label cap, DAG-safe privacy/category traversal); wired `make_set` into `analyst_tools.py` (with pure-`all_of` live-filter fast path guarding same-run `look_for_answer` conflicts and multi-source detection-`EXISTS` splits, always printing `order_note` on `take`/`take_percent`, `per` privacy gates and overlapping-group wording/notes, transitive `privacy_categories`, double-negated look-for `noes`-in-`none_of` note, 0-match `all_of` → `any_of` hint, and Step 5 `_merge_filters` `make_set` pointers); dropped `sample_captions`'s inline `filter` so `_FILTER_SCHEMA` is sent once (with migration hint in `_validation_message`, updating `bench_scaling.py` and `test_chat_tools.py`); updated `TOOLS_PROMPT`, `format_tool_digest`, `ToolCalls.tsx`, `fake_llm.py` (`[[fake:make-set]]`), `frontend/e2e/chat-image-sets.spec.ts`, `test_make_set.py` (including a 1,122-pair ID-set fast-path parity matrix), `test_analyst_tools.py` (256-combo matrix, 48 tool calls), and `test_router_import_guard.py`. Post-fix Step 8 trials matched or improved Existing 33 across all three models with `0/123` leaked replies: Qwen 4 35B-A3B Q8 **39/39** (`33/33` existing, `6/6` Step 1+5), Gemma 4 12B **37/39** (`32/33` existing [only `label-images`], `5/6` Step 1+5 including `build-a-set` and `look-for-combine`), and Gemini 2.5 Flash **32/39** full sweep (`30/33` existing, `2/6` Step 1+5, plus `look-for-combine` passing on transient retry for `33/39`; `build-a-set` hit the 4-round billed cap on retry after passing in 2 rounds pre-fix). Next is Step 9 ("Back to my filters").

### [x] Step 9 — "Back to my filters"

A `?filter=` link clears the filters the user had. Keep them when a link is applied and offer
"Back to my filters" beside the chip. It serves every link, Health's too, and is gallery work
only.

**Safeguard:** restore through the gallery's one writer (`writeSavedState`), with each search
box's draft seeded beside its value, or PM-012 comes back (`docs/dev/gallery/state.md` § The
debounce rules).

**Done when** an e2e test applies a link over existing filters and gets them back, also after
a reload.

*Completed 2026-12-24* on `feat/analyst-step-9-back-to-filters`: added `PreviousGalleryFilters`
(`hasAnyFilter`, `serializePreviousFilters`, `sanitizePreviousFilters`) and persisted
`activeLinkSpec` (`sanitizeFilterSpec` + `isLinkSpecStillActive`) inside
`gallery-state-${datasetId}` via `writeSavedState`, capturing active user filters (plus `page`
and `sortIdx`, leaving layout `expandedPaths`/`pins` live) whenever a valid `?filter=` link
arrives from a user-owned view (consecutive links from an unfiltered gallery save nothing;
narrowing a link keeps the original save; clearing everything a link set returns ownership to
the user so new filters replace the save while an empty cleared view preserves an older save);
flushed `writeSavedState` atomically in the link-consume effect before stripping `?filter=`;
added **Back to my filters** (`restore-previous-filters`) + dismiss **×**
(`dismiss-previous-filters`) beside the link chip (and for control-only links with no chip)
restoring through `writeSavedState` with both halves of `search`/`searchInput` and
`detectionLabel`/`detectionLabelInput` seeded synchronously (PM-012) and `prevSortIdxRef`
synced so restoring **Custom order** never writes `sort_order` onto outgoing link tiles, plus
subfolder repath/delete/cross-dataset-move bookkeeping; added Playwright E2E coverage in
`frontend/e2e/gallery-restore.spec.ts` and updated `docs/dev/gallery/state.md`,
`docs/dev/gallery.md`, `docs/gallery.md`, and `docs/analyst.md`. Next is Step 10 (existing
actions on any filter — split `docs/dev/analyst/action-kinds.md` first).

### [x] Step 10 — Existing actions on any filter

`score`, `move_to_rejects` and `check_captions` also take filters, images and sets. `score`
lets the card choose the checks. First split `docs/dev/analyst/action-kinds.md`, since steps
10 to 12 all add to it.

**Safeguards**

- Steps 10 to 12 all keep the existing rules: confirm, recount, `scope_key` pinned to exactly
  the images, and a snapshot or an Undo.
- `move_to_rejects` on a filter has no finding to take its reason from. Give it an explicit
  analyst reason in `gate_reasons`, and test the export, the kept count and a move back out.

**Done when** all three run from a `[[filter:N]]`, and their Health finding cards are unchanged.

*Completed 2026-12-24* on `feat/analyst-step-10-scoped-actions`: executed the queued split of
`docs/dev/analyst/action-kinds.md` → `docs/dev/analyst/action-image-jobs.md` (1,579w, 45%)
leaving `action-kinds.md` at 2,062w (59%); extended `ChoiceOut` and `ActionChoice` with
`multiple` (checkbox group serialized as comma-separated canonical values) and conditional
`when_key`/`when_value`, updated `_check_choice` and `ActionList.tsx` (`multiValues` with
`hasOwnProperty` empty-pick handling, `isChoiceActive`, live `action-checks`), fixed
`_filtered` for `images:` scopes, generalized `_scope_note`, and added `Action.preview_filter`;
extended `score` (`finding`, `filter`, `images`, `all`, with 6-check card picker
`SCORE_CHECK_OPTIONS` starting unticked + missing-scores note and conditional `aesthetic_model`
when `aesthetic` is ticked), `move_to_rejects` (`finding`, `filter`, `images`, deliberately no
`all`, excluding existing `rejects/` images via `~under_rejects()`, writing privacy-safe
`ANALYST_REJECT_REASON = "analyst_rejected"` in `gate_reasons`, narrowing preview
`filter_spec` with `in_rejects: False`, and verified against export preview, kept count, move
back out, and snapshot restore), and `check_captions` (`finding`, `filter`, `images`, `all`,
working on unchecked datasets, narrowing via `caption_match_clause("needs_check")` with
skipped-counts notes and `options_key` + `scope_key` guards); added
`backend/tests/test_chat_scoped_actions.py`, `[[fake:filter-actions]]`, and
`frontend/e2e/chat-scoped-actions.spec.ts` while leaving Health finding cards unchanged. Next
is Step 11 (`move_to_folder`).

### [x] Step 11 — `move_to_folder`

Through `image_move.move_to_subfolder`, on any filter, images or set, with its own Undo that
keeps each image's old folder in `chat_action_changes`. It needs File names on.

**Safeguard:** a folder name from the model passes the same guards as the route's own.

**Done when** a move, its Undo, and an Undo after the user moved one image again all pass.

*Completed 2026-12-24* on `feat/analyst-step-11-move-to-folder`: added inline
`move_to_folder` action (`scopes = {"finding", "filter", "images", "all"}`,
`needs = {"file_names"}`, `fold_args = False`, `snapshot = "never"`,
`invalidates = "subfolders"`) calling `image_move.move_to_subfolder(..., rename_on_move=False,
commit=False, clear_gate_flags=True)` with `_clean_folder` validating via
`utils.normalize_subfolder` (normalizing `"/"` to top level `""`, rejecting `..`,
whitespace-only, control chars, >64 chars, and `rejects` destinations with privacy-safe drop
reason `"use move_to_rejects to file images under rejects/"`), PK-only `_folder_scope_data`
excluding images already in the target folder (case-sensitive) and pinning `subfolder`,
`ids_key`, `rejects_leaving`, and `scope_key`, atomic `chat_action_changes` rows
(`kind="subfolder"` + `kind="gate_flags"` when leaving `rejects/`), `_folder_undo` restoring
only images still in the target folder (leaving manually moved images untouched, counting
moved-since and gone images, and restoring cleared `gate_rejected`/`gate_reasons` when
returning under `rejects/`), `_after_inline` `refresh_stats` + `ActionList.tsx`
`"subfolders"` invalidation, `_format_past_action` `file_names` + withholding gating,
`backend/tests/test_chat_folder_action.py`, `[[fake:folder-action]]`, and
`frontend/e2e/chat-folder-action.spec.ts`. Next is Step 12 (`recaption`).

### [x] Step 12 — `recaption`

A prompt of several lines, the model picked on the card, through `start_caption_job`. With
`{previous_caption}` it also rewrites captions. This needs structured arguments beyond the two
64-character ones; `update_content_groups` is the precedent.

**Safeguards**

- It overwrites, so it asks about the snapshot as `upscale` does (`Action.asks`), tries 5
  images first, and shows the billed and remote warnings.
- Never pass an empty id list to `start_caption_job`, which widens it to the whole dataset.

**Done when** a trial of 5, the full run and a restore all pass against `fake_llm`.

*Completed 2026-12-24* on `feat/analyst-step-12-recaption` (PR #303): added dedicated
`crucible-recaption` fenced block and linear-time parser in
`backend/services/analyst_recaption.py` (`scope:`, optional `style:`, verbatim multi-line
`prompt:` up to 4,000 chars with `{previous_caption}` support; stored in `ChatAction.scope_refs`
with no migration; hidden by `stripBlocks` and excluded from prose `invalid_refs`),
prompt-taking model filtering (`caption_setup.takes_prompt`, cached once per preview on
`Scope.cache["recaption_env"]`) with remote/billed warnings, unconditional snapshot asking
(`Action.asks = True`, `snapshot_asks_always`/`snapshot_options`), 5-image trial default
(`RECAPTION_TRIAL_SIZE = 5`, `ids[:5]`) with `GET …/continue-preview` (in-card 5-caption
sample review + remaining count + pinned detail + snapshot options) and atomic
`done → running` `POST …/continue` (**Run the rest** with snapshot asking, non-empty ID
guards, and `Scope.same_target` in-flight overlap detection), `[[fake:recaption-action]]`,
`backend/tests/test_chat_recaption_action.py`, and
`frontend/e2e/chat-recaption-action.spec.ts`. Next is Step 13 (counts per group).

### [x] Step 13 — Counts per group

1. **`breakdown` takes `filter_number`** and gives matching and total per group, so "how many
   pass per episode" is one call.
2. **`breakdown(by="video_frames")` numbers a filter per video** (it must also select
   `Video.id`).

**Safeguard:** check the query plans (`test_stats_plan.py`), since the views rely on a pinned
index.

**Done when** one call answers "how many pass per episode" on a 10,000-image dataset.

*Completed 2026-12-24* on `feat/analyst-step-13-counts-per-group` (PR #304): executed the queued splits
of `docs/dev/analyst/tool-catalog.md` → `tool-sets.md` and `docs/analyst-context.md` →
`docs/analyst-tools.md`; extracted shared `dataset_service.compute_score_spread`; added
optional `filter_number` on `BreakdownArgs` / `TOOLS["breakdown"]` (validated through
`_load_stored_filter` for privacy and live targets) supporting matching and total counts per
group across the grouped views (`video_frames`, `subfolder`, `label`, `detection_class`,
`edits`, `captioned_by`, `generated`, `content`, plus `look_for` newest-first, `scores`
filtered spread only, and `duplicates` omitting 0-match groups) with both live
filters and fixed `ChatImageSet`s; replaced `video_frames`'s O(videos × images) `LEFT OUTER
JOIN` with a single `_stats_scan`-pinned pass (`_video_frames_counts_stmt`, in
`test_stats_plan.py::SCANS`) + `Video.id`/`Video.filename` query and numbered
`{"source_video_id": video.id}` as `[[filter:N]]` per extracted video while `file_names` is
shared (skipping unextracted 0-frame videos and `file_names`-off calls; labeling per-row refs
`video: [[filter:N]]` / `group: [[filter:N]]` when filtered); pinned dataset-wide filtered
scans to `ix_images_dataset_id` and `source_video_id` scans to `ix_images_source_video_id`
while keeping `look_for` unpinned on `ix_look_for_results_run_answer_rank` (guarded by
`test_stats_plan.py::test_filtered_breakdown_scans_pin_dataset_wide_and_keep_selective_indexes`);
updated `format_tool_digest` in `analyst_context.py` for end-anchored video/filtered breakdown
refs, updated `ToolCalls.tsx` labels for all 11 views + `"for a filter"`, added 256-combo
privacy matrix coverage, 11-view + fixed-set tests, and a 10,000-image 20-episode test in
`backend/tests/test_analyst_tools.py`. Next is Step 14 (ordered browsing).

### [x] Step 14 — Ordered browsing

`sort_by` and `sort_order` on `view_images`, and a compact `list_images` for any filter or
set. Reuse `_apply_image_ordering` and `_ALLOWED_SORT_FIELDS`; only `video_order` is new. No
`sort_by` on `sample_captions`.

**Safeguards**

- `render_tool_result` cuts lines past the character cap while paging moves on by `limit`, so
  a listing would skip images without a word. Pass the cap to the handler and return the next
  position from what was shown.
- Sorting by `filename` needs File names on, or the order gives away hidden names.

**Done when** `ordered-browse` passes and a paged listing covers every image once.

*Completed 2026-12-24* on `feat/analyst-step-14-ordered-browsing` (PR #305): executed the queued split
of `docs/dev/analyst/trial-runs.md` → `docs/dev/analyst/trial-runs-2026-12.md`; added
`video_order` (`(source_video_id, source_timestamp_ms, source_shot_index, images.rowid)` with
nulls last on all three lineage columns in both directions) to
`image_filters._apply_image_ordering` outside `_ALLOWED_SORT_FIELDS` so
`test_image_sort_plan.py`'s single-column index guards stay intact; shared
`tool_result_budget` and `format_tool_item` in `analyst_context.py` between
`render_tool_result` and `_list_images` plus `list_images` digest extraction and updated
`TOOLS_PROMPT`/`VIEW_PROMPT`; passed `max_chars` into `ToolCtx`; added `sort_by`/`sort_order`
(reusing `_ALLOWED_SORT_FIELDS | {"video_order"}` with per-field asc/desc defaults and a
`file_names` privacy gate on `filename`) to `view_images` (keeping `sample_captions` free of
`sort_by`, with a helpful validation hint); added compact `list_images` (0-based `offset`
paging, `peek_numbers` + exact budget packing guaranteeing `out.cut == 0` and numbering only
shown rows, smart defaults for content groups / fixed sets / `source_video_id` / `created_at`)
and `ToolCalls.tsx` labels; verified full 256-combo privacy matrix, cap-aware paging across
60 images under varying `max_chars`, full pytest (`3,529` passed) + Playwright E2E (`373`
passed), and live `--only ordered-browse` trials passing **2/2** (Qwen 4 35B-A3B Q8 in 4.9 s
/ 2 rounds, Gemini 2.5 Flash in 7.2 s / 4 rounds, 0 leaks, recorded in
`docs/dev/analyst/trial-runs.md`). Next is Step 15 (re-flag from stored scores).

### [x] Step 15 — Re-flag from stored scores

1. **Record which threshold made the flags.** Nothing stores it today, so Health cannot tell
   that flags are out of date. Decide where first: a column on `Image` must be mirrored on
   `VersionImageState` (CLAUDE.md § Key invariants), and a value per dataset must allow for a
   score run over only some images. A snapshot restore brings old flags back either way.
2. **Re-flag for one dataset, with no model run:** blur, noise, uniformity, watermark and
   NSFW. Duplicates are left to the Technical scan.
3. **Health says when flags were made with another threshold**, with a button to re-flag.

**Safeguards**

- **Never re-flag on its own.** Flags decide what an export leaves out and feed the ComfyUI
  run gate, so a re-flag can change a later export.
- Show the count before and after, act on one dataset, and take a snapshot.
- Go through one writer that copies `quality_flags` before changing it, and test that it
  gives the same flags as a full re-score, including at the threshold itself (the stored
  scores are rounded).

**Done when** changing the blur threshold marks Health's finding out of date, and one
confirmed click corrects it.

*Completed 2026-12-25* on `feat/analyst-step-15-reflag` (PR #306): added nullable JSON `flag_thresholds`
on `Image` and `VersionImageState` (migration `e1a9c5b3d7f2`, mirrored in `_PIXEL_QUALIFIERS`
and all 5 rebuild paths, deliberately omitted from snapshot diffs so unchanged-flag rows do
not clutter diffs); created `backend/services/reflag_service.py` with the 5 `FLAG_RULES`
(`blur`, `noise`, `uniformity`, `watermark`, `nsfw`), `evaluate_flag` over rounded stored
precision (and updated `technical_scorer.py`, `aesthetic_scorer.py`, `nsfw_scorer.py` to
evaluate through it so full re-score == re-flag even at the threshold boundary), single
copy-then-reassign writer `merge_flags_and_thresholds` (shared by `quality._write_score_chunk`,
`detection._apply_watermark_flag` which records `"watermark_source": "detection"`, and
`reflag_dataset_rows`), `_stats_scan`-pinned `preview_reflag` (accepting optional
`threshold_overrides` for Step 16), and `start_reflag` (validating `expected_thresholds`,
`dataset_busy` and active `quality_score`/`quality_reflag` jobs, skipping `scores_stale=True`
rows so inpainted watermarks are not re-flagged, and offering a user-toggleable `take_snapshot`
option — default on when versioning is enabled, freely unchecked by the user, background
`quality_reflag` job whenever taking a snapshot above 100 images in `auto` or `manual` mode,
with 120 s shutdown grace in `NON_COOPERATIVE_GRACE` and requiring a recorded
`watermark_threshold` to protect pre-migration detection-synced watermark flags); folded
per-rule out-of-date counts into
`health_service._health_counts_stmt` (`HEALTH_ENDPOINT_SCANS` stays 8), added
`HealthReport.outdated_flags`, per-finding `flagged_at_threshold`/`outdated_images`/`would_be_count`,
`numbers`-only analyst context notice, Health `outdated-flags-banner`, `FindingCard` badge +
button, `ReflagModal` with before/after counts and snapshot toggle, `SettingsPage` Health
invalidation, `VersionsPage` `Pre-reflag` badge, and `TopBar` `quality_reflag` invalidation.
Verified with `pytest backend/tests/ -q` (`3,573` passed, `17` skipped), `check_migrations.py`,
`check_docs.py`, `ruff`, `npm run build`, `npm run typecheck:e2e`, and Playwright E2E (`e2e/health.spec.ts` `9` passed). Next is Step 15b (faster custom content groups) or Step 16 (threshold suggestions and
closing the plan).

### [x] Step 15b — Faster custom content groups

Added on 2026-12-24 by the user's request, after custom groups felt slow on a dataset of
10,000 images. Not analyst-only: the Gallery and Health dialogs, `search_visual`, look-for
and `update_content_groups` share this code. Timed that day on a throwaway 10,000-image
database (Windows, SSD, warm, synthetic vectors, real CLIP weights):

- **CLIP is loaded and unloaded on every run that has phrases.** The load takes about 2.0 s
  (5.9 s for the first in a process, imports included); encoding 40 phrases on a loaded
  model takes 58 ms.
- **Independent mode multiplies the rows.** It came after the 2026-12-20 performance pass,
  so `bench_scaling.py` never timed it. The rest of a run, without CLIP, in ms:

| Run, `balanced` | Member rows | Read | Maths | Write | Summary | Total |
|---|---|---|---|---|---|---|
| 20 groups, Linked | 10,000 | 62 | 33 | 66 | 84 | 259 |
| 20 groups, Independent | 63,914 | 63 | 60 | 346 | 754 | 1,268 |
| 100 groups, Independent | 303,603 | 61 | 593 | 1,668 | 3,563 | 6,096 |

The Gallery asks for the same summary when it opens (`include_examples=false`): 0.7 s at 20
Independent groups and 3.5 s at 100.

1. **Measure first.** Give `bench_scaling.py` an Independent case and a real CLIP load, and
   record before and after as an addendum to
   `backend/scripts/scaling_bottlenecks_report.md`.
2. **Remember encoded phrases** in `backend/ml/clip_text.py`, in memory and bounded, so a run
   that changes only strictness, examples or which groups are on never loads CLIP.
3. **Skip the random fill when CLIP is built** (`aesthetic_scorer.build_clip_vit_l14`).
   open_clip fills the model with random numbers, then loads the real weights over them:
   about 1.2 s of a 1.7 s build. Without the fill it took 0.5 s, and all 446 tensors and
   every buffer were identical. Every feature that loads this model gains.
4. **Count members in one pass** (`content_groups_service._grouping_stats`). Its two queries
   look up `images` once per member row, twice over: 1,038 and 2,408 ms at 100 groups. Reading
   the dataset's ids and vector flags once, then counting in Python, took 153 ms for both,
   with the same counts. A materialized CTE took 126 ms for the first query alone.
5. **Insert members with a driver-level `executemany`** (`_write_grouping`). Raw `sqlite3`
   wrote the 100-group rows in 560 ms, so expect a little more through the session.

**Safeguards**

- **The groups must not change.** Members, scores, ranks and counts match the old code on the
  same vectors, in Linked and Independent mode, and with images deleted, moved or cleared
  since the grouping.
- **Key the phrase cache by device.** GPU and CPU vectors (`clip_text_on_cpu`) may differ in
  the last digits, and so may one phrase encoded in another batch (up to 1.8e-7, measured).
- **Do not patch torch's random functions for the whole process.** The timing check did, but
  other threads build models too. Find a way limited to this build, and fail loudly if a
  weight was not loaded.
- The delete, the insert and the commit stay one transaction, and CLIP still unloads after use
  (batch G's ruling 18).

**Measured and left alone:** at 10,000 images `find_near_duplicates` took 0.2 to 0.4 s, and
`make_set` 0.2 s ranked by three scores.

**Done when** the new benchmark cases show the gain at 10,000 images, a second run with the
same phrases loads no model, and the before and after groupings are identical.

*Completed 2026-12-25* on `feat/analyst-step-15b-faster-content-groups`: added Independent-mode
20-group and 100-group custom-grouping + summary cases and an opt-in real-CLIP `clip_text`
group (`--clip-gpu`) to `backend/scripts/bench_scaling.py` and recorded before/after results
in `backend/scripts/scaling_bottlenecks_report.md` § Addendum 2026-12-25; implemented
thread-local `torch.device("meta")` + `load_state_dict(..., strict=True, assign=True)` with
`_assert_no_meta_tensors` and per-process checkpoint path resolution in
`aesthetic_scorer.build_clip_vit_l14` (`2,384 ms -> 516 ms`, `x0.22`, bit-for-bit identical
across all 446 params, `attn_mask`, preprocess, and `encode_text`); added a bounded
device-keyed in-memory LRU cache (`PHRASE_CACHE_MAX = 2048`) to `backend/ml/clip_text.py`
(`encode_texts(40)` second call `2.1-2.7 s -> 0.0 ms`, zero model load, partial misses
encoding only missing phrases and still unloading CLIP); rewrote
`content_groups_service._grouping_stats` to read live `(id, has_vector)` once via
`STATS_SCAN_INDEX` and scan `(group_id, image_id)` in 10-group chunks off the covering PK
index with zero joins to `images` (`GET /content-groups/?include_examples=false` at 100
Independent groups / 10.5k vectors `4,059 ms -> 274 ms`, `x0.07`, 12.2 MB peak); and
switched `_write_grouping` to batched `ContentGroup` flush + driver-level `exec_driver_sql`
`executemany` in 50,000-row tuple chunks inside the same atomic transaction (`regroup_custom`
100 Independent groups `6,669 ms -> 2,159 ms`, `x0.32`). Next is Step 16 (threshold
suggestions and closing the plan).

### [ ] Step 16 — Threshold suggestions, and closing the plan

1. **The analyst may suggest a threshold** as a confirmed action, with the count it would
   flag. The card says that thresholds are shared by every dataset.
2. Set the final loop-limit defaults from the logged trials.
3. Run the end-of-branch doc audit over every step, move the durable rationale out of this
   folder, and delete it.

**Done when** no doc links to this folder and the roadmap lists the work under Landed.

## Not in this plan

Export, copying to another dataset, cropping, detection and multi-step plans run from one
confirm. Several have their job body inside a route and need a start function first.

## Gates for every step

`python -m pytest backend/tests/ -q`, `python scripts/check_migrations.py` after a migration,
`ruff check backend`, `python scripts/check_docs.py`, and in `frontend/`
`npm run build`, `npm run typecheck:e2e` and `npx playwright test`. New tools and arguments
join `test_analyst_tools.py`'s 256-combination privacy matrix. Topic and user docs change in
the same PR. `docs/dev/pending-splits.md` lists the files to split before adding to them;
`docs/dev/analyst/chat.md` and `docs/dev/analyst/images.md` are close to their budget too.

## Open questions

1. ~~Does `tool_choice="auto"` on the wrap-up round stop the leak on llama.cpp-style servers?
   (Step 1.)~~ **Answered (2026-12-22, Step 1):** Yes on both Strata (Qwen 4) and LM Studio
   (Gemma 4); see Step 1's completion note and `docs/dev/analyst/trial-runs-2026-12.md`.
2. ~~Is 0.96 right on other shows, and on datasets that are not video frames? (Step 7.)~~
   **Answered (2026-12-23, Step 7):** Yes — read-only calibration on `Anime-2000s` (9,952
   frames across 33 videos, both within-video and across-videos) and `test2` (804 non-video
   images) confirmed `0.96` as the knee before mixed shots and chaining drift (`trial-runs.md`).
3. ~~Does `make_set` stay usable for a 12B model with `rank_by`, `take` and `per` on it?
   (Step 8.)~~ **Answered (2026-12-23, Step 8):** Yes — Gemma 4 12B passed both
   `build-a-set` (3 rounds: parallel `count_images` + `make_set` with `any_of`, `none_of`,
   `rank_by`, `take=2`, `per="folder"`) and `look-for-combine` (2 rounds), scoring `37/39`
   overall (`32/33` existing, `5/5` built Decision 25 conversations) with `0/41` leaked
   replies.
4. Final loop-limit defaults, and whether calls per round earns its setting. (Step 16.)
