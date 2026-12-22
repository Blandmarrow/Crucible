# Analyst: reliable replies, image sets, and wider actions

**Status: transient.** Created on branch `feat/analyst-tool-limits-and-near-dupes` on
2026-12-22 and re-ordered the same day under
[decision 25](../decisions/25-analyst-tool-limits-and-near-duplicates.md)'s amendment. The
rulings live there; this file holds the diagnosis, the build stages and each stage's
safeguards. When the work is done, move its durable rationale into the `docs/dev/analyst/`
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
- **Hold the tool count down.** With every category on, the schemas are about 21,000
  characters (roughly 5,300 tokens) on every request, and the filter schema (about 6,200) is
  sent twice.

## Build stages

Each stage is its own PR, in this order. Each has **safeguards**, which are requirements of
the stage, not suggestions.

### Stage 1 — Reliable replies and loop limits

**PR 1a, reliability.** No new settings.

1. **Wrap-up notice.** When tools have been used and `offer` turns False, tell the model it
   has reached this turn's tool limit, which limit, and to answer from what it has. If
   pictures were just sent, put the notice in that same user message: strict chat templates
   refuse two user messages in a row.
2. **Leak guard.** Hold back streamed text from a possible `<tool_call` start, on every
   round and not only the last, and drop a complete block. Clean before `_execute`'s
   empty-answer test, so a reply that was only tags ends as `error_kind="tools"`. `_history`
   cleans old rows as it reads them, before its "has content" test; no migration.
   Trial first whether keeping `tool_choice="auto"` on the wrap-up round, and refusing its
   calls once, avoids the leak at its source.
3. **Digest of past tool calls.** Under each past reply that used tools, `_history` adds one
   line: each tool's name and the filter numbers and counts it returned. The line is a pure
   function of the stored rows, so the prompt cache still matches.
4. **Feedback on actions.** Store why a line was dropped and show it under the reply ("1
   suggestion could not be used: unknown action"). The next context lists past actions with
   their state and counts.
5. **Numbers resolve as of the reply.** A chip links only to a number issued by the time its
   reply finished. The next context names any number the reply made up.
6. **Window check.** Before each round, compare the grown request with the known window, and
   lower the images still allowed to what fits.
7. **First-token wait** becomes `max(FIRST_TOKEN_S, cfg.timeout_s)`.

**PR 1b, limits as settings.**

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

**Safeguards**

- The guard matches the exact tag only. Test tags split across stream pieces, a block that
  never closes, and a reply that writes about `<tool_call>` in prose or a code block.
- The digest never carries arguments: `count_images` with label names records only the
  `numbers` category, so a digest of its arguments would leak them once Tags is off. A
  withheld reply gets no digest.
- An action's outcome names a label or a folder only while its category is on.
- Billed defaults do not change.
- `TOOL_RESULT_MIN_CHARS` times the calls in a round must not pass the turn's cap.

### Stage 2 — Better filters

1. **Narrow a numbered filter:** `count_images` takes `filter_number` with `filter`, and both
   must hold. Two different values for one key are refused, naming the key and Stage 3's tool.
2. **Several scores:** a flat list of `{field, min, max}`, turned into `score_filters`.
3. **Number the look-for "no" answers** as well as the "yes" ones.
4. **`search` also matches `Image.filename`.**

**Safeguards**

- Run `_stored_refusal` on the base filter as well as the new one.
- The `search` change reaches the gallery's search bar, so "select all" after a search can
  hold more images than before. Say so in the release notes, and test video frames, renamed
  images and `test_image_select_all_scope.py`.

### Stage 3 — Image sets and near-duplicates

**PR 3a, sets.**

1. **Storage:** a set (chat, dataset, how it was made, the privacy categories it came from)
   and its members (image, group, `keep` or `extra`, score, rank). `chat_refs` is not the
   place for up to 20,000 ids.
2. **Filter keys** `image_set` and `image_set_part`, modelled on `look_for_run` and
   `look_for_answer` (`look_for_service.answer_filter`). A set is then an ordinary
   `[[filter:N]]`, so gallery links, `view_images`, `search_visual` and actions take it.
   Touch points: `ImageFilterParams`, `FilterSpec` and its parity tests,
   `_apply_image_filters`, `analyst_refs` (`canonicalize_filter`, `describe_filter`,
   `check_attachable_filter`), `filterLink.ts`, `frontend/src/api/images.ts`.
3. **One flat tool, `make_set`:** `all_of`, `any_of` and `none_of` over filter numbers, with
   no nesting; then optionally `rank_by` (one to three scores, averaged by percentile) or
   `random`, `take` (a count or a percentage) and `per` (folder, video, label, content group).
   When the request is only an "and" that one `FilterSpec` can hold, the tool returns that
   filter instead of a set.
4. **`search_visual` numbers its whole match** as a set.
5. **Send the filter schema once.** `sample_captions` keeps `finding_id` and `filter_number`
   and drops its inline `filter`, if trials show small models cope with the extra call.
6. **A set says how it was made.** Store the recipe (the filters combined, the ranking, the
   limits) and show it in Crucible's words on the chat chip and the gallery chip: "Prune ·
   blur over 40 · not flagged has_watermark · top 10 per folder".
7. **A way back in the gallery.** A `?filter=` link clears the filters the user had. Keep them
   when a link is applied and offer "Back to my filters" beside the chip. This serves every
   link, Health's too. Normal gallery filters still narrow a set further.

**PR 3b, `find_near_duplicates`.** Read-only, on the CPU, over stored vectors.

1. Compare CLIP image vectors for every pair within a video; images that are not frames are
   compared within the scope given, in chunks. Arguments: `filter_number`, `similarity_min`
   (starting at 0.96), `include_flagged` (default false). pHash is reported beside each pair,
   not used as the gate. DINO waits until it is measured.
2. Return sets, not pairs: "369 groups, 451 extras: `[[filter:7]]`; all members:
   `[[filter:8]]`", then a few sample groups to check with `view_images`. The kept image is
   the group's sharpest (`blur_score`), then its earliest.
3. Report how many images have no vector, and mention `duplicate_threshold` as the dataset-wide
   alternative.

**Safeguards**

- **Privacy:** `_stored_refusal` reads a spec's keys, and an opaque set id would hide that a
  set came from a caption search. Check the set's stored categories on every use, taking in
  those of the filters it was made from.
- **"Not" over a look-for run means "answered no".** A trial asks 25 images, so "did not
  answer yes" would let in everything never asked. `make_set` leaves unanswered images out of
  such a result and says how many.
- **The recipe's words follow the privacy rules.** The user's chip names folders and labels;
  the model's copy leaves out a name whose category is off, as `describe_filter` does now.
- **"Back to my filters" restores through the gallery's one writer** (`writeSavedState`), with
  each search box's draft seeded beside its value, or PM-012 comes back
  (`docs/dev/gallery/state.md` § The debounce rules).
- **A set that is gone matches nothing**, in the query, the link and an action, and its chip
  says so. Every read ties the set to its dataset, as `answer_filter` does.
- **A set is fixed; a filter is live.** The chip and the tool's result say which.
- Ranking by aesthetic score over images scored by two models gives a warning. Images with no
  value for `rank_by` are left out and counted.
- Groups made by chaining can drift. Show the largest group's size, and test a chain whose
  ends are not alike.
- Delete a chat's sets with the chat, and test the migration on a copy of a real database.

### Stage 4 — Wider actions

1. **Scopes:** `score`, `move_to_rejects` and `check_captions` also take filters, images and
   sets. `score` lets the card choose the checks.
2. **`move_to_folder`**, through `image_move.move_to_subfolder`, with its own Undo that keeps
   each image's old folder in `chat_action_changes`.
3. **`recaption`:** a prompt of several lines, the model picked on the card, through
   `start_caption_job`. With `{previous_caption}` it also rewrites captions. This needs
   structured arguments beyond the two 64-character ones; `update_content_groups` is the
   precedent.

Export, copying to another dataset, cropping, detection and multi-step plans are not in this
plan. Several have their job body inside a route and need a start function first.

**Safeguards**

- Every new action keeps the existing rules: confirm, recount, `scope_key` pinned to exactly
  the images, and a snapshot or an Undo.
- `move_to_rejects` on a filter has no finding to take its reason from. Give it an explicit
  analyst reason in `gate_reasons`, and test the export, the kept count and a move back out.
- `recaption` overwrites, so it asks about the snapshot as `upscale` does (`Action.asks`),
  tries 5 images first, and shows the billed and remote warnings.
- A folder name from the model passes the same guards as the route's own.
- Never pass an empty id list to `start_caption_job`, which widens it to the whole dataset.

### Stage 5 — Counts per group and ordered browsing

1. **`breakdown` takes `filter_number`** and gives matching and total per group, so "how many
   pass per episode" is one call.
2. **`breakdown(by="video_frames")` numbers a filter per video** (it must also select
   `Video.id`).
3. **Ordered browsing:** `sort_by` and `sort_order` on `view_images`, and a compact
   `list_images` for any filter or set. Reuse `_apply_image_ordering` and
   `_ALLOWED_SORT_FIELDS`; only `video_order` is new. No `sort_by` on `sample_captions`.

**Safeguards**

- `render_tool_result` cuts lines past the character cap while paging moves on by `limit`, so
  a listing would skip images without a word. Pass the cap to the handler and return the next
  position from what was shown.
- Sorting by `filename` needs File names on, or the order gives away hidden names.
- Check the query plans (`test_stats_plan.py`), since the views rely on a pinned index.

### Stage 6 — Thresholds, last

1. **Re-flag from stored scores**, for one dataset, with no model run: blur, noise,
   uniformity, watermark and NSFW. Duplicates are left to the Technical scan.
2. **Health says when flags are older than the threshold** beside them.
3. **The analyst may suggest a threshold** as a confirmed action.

**Safeguards**

- **Never re-flag on its own.** Flags decide what an export leaves out and feed the ComfyUI
  run gate, so a re-flag can change a later export.
- Show the count before and after, act on one dataset, and take a snapshot.
- Thresholds are shared by every dataset. The card says so before one is changed.
- Go through one writer that copies `quality_flags` before changing it, and test that it
  gives the same flags as a full re-score, including at the threshold itself (the stored
  scores are rounded).

## Trials

Ordinary tests do not show a model getting worse at choosing tools. So **stages 1 to 3 run
`scripts/analyst_trials.py` before and after**, on the same models: Qwen 4 35B-A3B and Gemma
4 12B locally, and Gemini 2.5 Flash. Time one short request first. New conversations:

- `near-dupes-video`: a seeded folder with unflagged near-duplicates and look-alikes; ends in
  an `add_label` card on the extras.
- `build-a-set`: two scores, one exclusion, top N per folder; ends in a card on the set.
- `look-for-combine`: yes on one phrase and no on two, with some images never asked.
- `go-on`: a task cut off by the round limit, then "go on"; passes without repeating its
  lookups or copying the digest line.
- `ordered-browse`: frames in time order through `list_images` or `view_images`.

Log rounds, peak calls per round and images per reply, and set the final defaults from them.

## Gates for every stage

`python -m pytest backend/tests/ -q`, `python scripts/check_migrations.py` after a migration,
`ruff check backend`, `python scripts/check_docs.py`, and in `frontend/`
`npm run build`, `npm run typecheck:e2e` and `npx playwright test`. New tools and arguments
join `test_analyst_tools.py`'s 256-combination privacy matrix. Topic and user docs change in
the same PR; `docs/dev/pending-splits.md` lists the files to split before adding to them.

## Open questions

1. Does `tool_choice="auto"` on the wrap-up round stop the leak on llama.cpp-style servers?
2. Is 0.96 right on other shows, and on datasets that are not video frames?
3. Does `make_set` stay usable for a 12B model with `rank_by`, `take` and `per` on it?
4. Final loop-limit defaults, and whether calls per round earns its setting.
