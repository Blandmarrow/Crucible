# Model trial runs

**Status: living.** Post-M12 dated run records for the analyst trials (from 2026-12-20
onward). New trial results go here and, when they change the advice, update the user doc's
model line. Earlier M12 runs (2026-11 through Batch G, 2026-12-15) live in
[trial-runs-m12.md](trial-runs-m12.md). How the trial script runs and what passes is
[trials.md](trials.md); what the runs taught (§ Observations) is
[trial-results.md](trial-results.md); the family hub is [../analyst.md](../analyst.md).

## Analyst expansion (Parts A–C)

2026-12-20, the four new conversations (`--only widened-filter,content-groups,version-live-diff,context-gaps`),
Max tokens 16,000, tool probe (2.4 s) and vision check (2.8 s) passed:

| Model | Passed | `widened-filter` | `content-groups` | `version-live-diff` | `context-gaps` | Notes |
|---|---|---|---|---|---|---|
| Qwen 3.8 Flash (`qwen3.8-flash-next-unsloth-ud-iq4_xs`, Strata) | 4 of 4 | pass (5.5 s) | pass (22.2 s) | pass (9.1 s) | pass (10.2 s) | 56 s total; zero invented refs; called every expected tool and kept the CLIP reliability caveat |

## Full 29-conversation sweep (2026-12-20)

All 29 conversations (batches A–G plus the four analyst-expansion conversations), Max tokens
16,000, every tool-call probe and vision check passed, zero invented references across all
13 runs (377 conversations). Three passes per local model, one pass on Gemini 2.5 Flash
(`--pause 8`, zero rate-limit errors). Local runs used Strata 0.2.28 (vision on; engine
0.1.73 for Flash, 0.1.76 for Qwen 4) and LM Studio (`--parallel 1`).

| Model | Engine & context | Passed | Short of full | Typical run |
|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k | 86 of 87 (28, 29, 29) | `actions-check` 2/3 | ~49 s |
| Qwen 3.8 27B (`qwen3.8-27b`, Q4_K_XL) | LM Studio, 32k | 85 of 87 (29, 27, 29) | `note-remove` 2/3, `settings-dismiss` 2/3 | ~205 s |
| Qwen 3.8 Flash (`qwen3.8-flash-next-unsloth-ud-iq4_xs`) | Strata, 64k | 84 of 87 (27, 29, 28) | `actions-check` 2/3, `label-finding` 2/3, `settings-dismiss` 2/3 | ~147 s |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | LM Studio, 64k | 79 of 87 (28, 24, 27) | `label-images` 1/3, `view-sample` 1/3, `actions-check` 2/3, `edit-trigger` 2/3, `look-for` 2/3, `view-finding` 2/3 | ~107 s |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 8`) | 23 of 29 | `actions-caption`, `actions-check`, `label-images`, `edit-merge`, `look-for`, `context-gaps` | 128 s replies (361 s wall) |

Notes from the sweep:
- All three larger local models (Qwen 4 Q8, Qwen 3.8 27B, Qwen 3.8 Flash) passed 12 of 12 on
  both the four vision conversations and the four expansion conversations. Both
  `settings-dismiss` misses (Qwen 3.8 27B run 2, Qwen 3.8 Flash run 1) wrote the right
  `dismiss short_captions` line plus an extra `add decision` line; Qwen 3.8 27B's
  `note-remove` miss was an LM Studio HTTP 500 after an invalid `crucible-notes` tool call;
  Qwen 3.8 Flash's `label-finding` miss labelled the exact right two images by `images:1,2`
  rather than `short_captions`.
- Gemma 4 12B passed 12 of 12 on the four expansion conversations. Three of its eight misses
  were still calling the white framed square "light gray" or "gray" (`view-sample` 1/3,
  `view-finding` 2/3; [trial-runs-m12.md](trial-runs-m12.md) § Batch F, images); every other
  colour was named right in every run.
- Gemini 2.5 Flash passed all four vision conversations and three of four expansion
  conversations. Five of its six misses ran a lookup and then described the next step or
  asked for confirmation in prose instead of emitting a `crucible-actions` block (in
  `look-for` it filtered on `has_watermark` instead of proposing `look_for`); `context-gaps`
  read the mean score from context rather than calling `breakdown(by="scores")`.

## Analyst visual search and custom content groups (2026-12-22)

The four Stage 5 conversations
(`--only clip-search,content-filter-combine,content-groups-create,content-groups-edit`),
Max tokens 16,000, `clip_text_on_cpu=True` with CPU-encoded QuickGELU CLIP ViT-L/14 vectors
on the eight coloured squares. Every tool-call probe and vision check passed; three passes
per local model and one paced pass on Gemini 2.5 Flash (`--pause 8`). Total across all five
models: **50 of 52** with no prompt changes needed.

| Model | Engine & context | Passed | Short of full | Typical run |
|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k | 12 of 12 (4, 4, 4) | — | ~9 s |
| Qwen 3.8 27B (`qwen3.8-27b`, Q4_K_XL) | LM Studio, 32k | 12 of 12 (4, 4, 4) | — | ~31 s |
| Qwen 3.8 Flash (`qwen3.8-flash-next-unsloth-ud-iq4_xs`) | Strata, 64k | 11 of 12 (3, 4, 4) | `clip-search` 2/3 | ~27 s |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | LM Studio, 64k | 11 of 12 (4, 4, 3) | `content-filter-combine` 2/3 | ~19 s |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 8`) | 4 of 4 | — | 17 s replies (57 s wall) |

Notes from the run:
- Across all five models combined, `content-groups-create` and `content-groups-edit` passed
  13 of 13 runs each (emitting valid `crucible-content-groups` blocks with `refusals == []`
  on preview and preserving existing phrases/excludes on edit after calling
  `breakdown(by="content")`). After the review prompt update (making `edit`'s `examples:`
  append while `phrases:`/`exclude:` replace, with full phrases in `breakdown(by="content")`),
  all five models were re-run on `content-groups-create` and `content-groups-edit` and passed
  **10 of 10** (Qwen 4 35B Q8 2/2, Qwen 3.8 Flash 2/2, Qwen 3.8 27B 2/2, Gemma 4 12B 2/2,
  Gemini 2.5 Flash 2/2 after one transient 503 retry).
- Qwen 3.8 Flash's single miss (`clip-search` pass 1) ran `search_visual` + `view_images`,
  correctly identified `[[image:1]]` as red, and then flagged that the red square did not
  match its fox caption by writing `[[finding:captions_unchecked]]` while stating that the
  finding was not listed — tripped only by the invented-reference check.
- Gemma 4 12B's single miss (`content-filter-combine` pass 3) called
  `breakdown(by="content")` and stopped without intersecting `captioned: true` via
  `count_images`; passes 1 and 2 passed 4 of 4.

## Decision 25 "before" baseline and wrap-up probe (2026-12-22)

Step 1 baseline ahead of any code changes in
[analyst-loop-plan/README.md](../analyst-loop-plan/README.md) (branch
`feat/analyst-step-1-trials`, Max tokens 16,000, every tool-call probe and vision check
passed, zero invented references across all three runs).

### Wrap-up probe (`--probe-wrapup`)

Tested four wrap-up variants over the same post-tool-round prefix (`count_images` returned,
`breakdown(by="subfolder")` still pending) on both local engines:

| Server & model | Control (`none`, no notice) | Variant A (notice + `none`) | Variant B (notice + `auto`) | Variant C (no notice + `auto`, refuse once) |
|---|---|---|---|---|
| Strata 0.2.28 · Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`, 32k) | **leaked** `<tool_call><function=breakdown>…` (1.0 s) | clean answer, 943 chars (1.3 s) | clean answer on call 1, 662 chars (0.9 s) | call 1 parsed `breakdown({"by":"subfolder"})` cleanly (0 leak, 0.3 s); call 2 after refusal answered cleanly, 784 chars (0.8 s) |
| LM Studio · Gemma 4 12B (`google/gemma-4-12b-qat`, 64k, `--parallel 1`) | **leaked** `<\|tool_call>call:breakdown{}<tool_call\|>` (1.7 s) | clean answer, 261 chars (3.2 s) | clean answer on call 1, 267 chars (2.9 s) | call 1 parsed `breakdown({"by":"subfolder"})` cleanly (0 leak, 0.5 s); call 2 after refusal answered cleanly, 224 chars (5.6 s) |

**Design takeaway for Step 2:** both local engines disable their tool-call parser under
`tool_choice="none"`, leaking raw syntax when the model still tries to call a tool.
Sending the wrap-up notice as a `user` message after `tool` works on both engines without
template errors, and keeping `tool_choice="auto"` with a single tool-refusal fallback
captures stubborn calls as structured `tool_calls` with zero leaked text and recovers into
a clean answer. The stream leak guard should remain as defense-in-depth on every round and
cover both Qwen (`<tool_call`) and Gemma 4 (`<|tool_call` / `<|call:`) tag formats.

**Step 2 re-check (2026-12-22, notice inside the trailing `tool` message):** to keep strict
`assistant → tool → assistant` role order for servers such as Mistral, `_append_wrapup_notice`
appends the notice to the trailing `tool` message (keeping the merge into `view_images`'s
`user` message). Re-running `--probe-wrapup` with that wire shape confirmed both local
engines still answer cleanly on call 1 with zero leaks:

| Server & model | Control (`none`, no notice) | Variant A (`tool` notice + `none`) | Variant B (`tool` notice + `auto`) | Variant C (no notice + `auto`, refuse once) |
|---|---|---|---|---|
| Strata 0.2.28 · Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`, 32k) | **leaked** `<tool_call><function=breakdown>…` (1.27 s) | clean answer, 1,152 chars (1.64 s) | clean answer on call 1, 673 chars (0.89 s) | call 1 parsed `breakdown({"by":"subfolder"})` cleanly (0 leak, 0.48 s); call 2 after refusal answered cleanly, 629 chars (0.81 s) |
| LM Studio · Gemma 4 12B (`google/gemma-4-12b-qat`, 64k) | **leaked** `<\|tool_call>call:breakdown{}<tool_call\|>` (1.16 s) | clean answer, 285 chars (2.78 s) | clean answer on call 1, 253 chars (0.48 s) | call 1 parsed `breakdown({"by":"subfolder"})` cleanly (0 leak, 0.20 s); call 2 after refusal answered cleanly, 224 chars (8.38 s) |

### Full 38-conversation "before" sweep

All 38 conversations (33 existing plus the 5 new multi-step conversations `go-on`,
`near-dupes-video`, `build-a-set`, `look-for-combine`, and `ordered-browse`), with
`clip_text_on_cpu=True` for `clip-search` and `--pause 8` on Gemini 2.5 Flash:

| Model | Engine & context | Passed (all 38) | Existing 33 | New 5 | Max rounds | Peak calls/rd | Max images/reply | Leaked replies | Wall time |
|---|---|---|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k | 30 / 38 | 30 / 33 | 0 / 5 | 4 | 6 | 8 | 4 / 40 | ~2m 20s |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | LM Studio, 64k | 24 / 38 | 24 / 33 | 0 / 5 | 4 | 1 | 8 | 4 / 40 | 5m 36s |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 8`) | 30 / 38 | 30 / 33 | 0 / 5 | 4 | 5 | 5 | 0 / 40 | 12m 56s |

Notes from the baseline:
- **Zero passes on the five new conversations across all three models**, reproducing every
  failure mode Decision 25 targeted:
  - `go-on`: both local models hit the 2-round cap and leaked raw tool-call tags on Turn 1,
    then repeated Turn 1's snapshot calls on Turn 2 (`compare_snapshot` on Gemma 4;
    `list_snapshots` + `compare_snapshot` on Qwen 4), hit 4 rounds, and leaked again.
    Gemini 2.5 Flash repeated four Turn-1 calls on Turn 2 and ended in `error (tools)`.
    Both local models also noted that `compare_snapshot` reports `1 caption changed` across
    4 modified images without naming which single image had its caption edited.
  - `near-dupes-video`: Qwen 4 and Gemma 4 hit 4 rounds and leaked raw tool-call syntax;
    Gemini 2.5 Flash hit 4 rounds and ended in `error (tools)`.
  - `build-a-set`: all three models hit `ToolFilter`'s single-score restriction (rejected
    passing both aesthetic and blur filters); Qwen 4 explicitly listed the three missing
    capabilities (multi-score filter, per-folder top-N ranking, watermark list), while
    Gemini ended in `error (tools)`.
  - `look-for-combine`: Qwen 4 proposed `images:1,4,5,6` (`pip_00`, `pip_01`, plus the two
    unanswered images `pip_04` and `pip_05`), noting that `breakdown(by="look_for")` exposes
    only yes-links and not explicit "no" answers; Gemma 4 stopped and asked; Gemini ended
    in `error (empty)`.
  - `ordered-browse`: Gemma 4 hit 4 rounds (rejected `view_images(limit=5)` > 4) and leaked;
    Qwen 4 called `get_image` five times to reconstruct timestamps accurately but ran out of
    rounds before viewing images; Gemini viewed all 5 frames in two pages and named every
    colour right, but listed them in alphabetical filename order rather than video order.
- **Leaked tags outside the wrap-up round:** Qwen 4 also leaked
  `<tool_call><function=crucible-actions>…` on a normal round (`edit-replace`, round 1),
  confirming Step 2's leak guard must run on every round, not only the wrap-up round.
- **Existing-33 misses:** Gemini's 3 misses (`label-remove`, `look-for-not`, `context-gaps`)
  were all transient HTTP 503s (30/30 on completed calls). Qwen 4 missed `settings-set`
  (added an extra `dismiss no_license`), `edit-replace` (leaked `crucible-actions` as a tool
  call), and `look-for-not` (called `search_visual` instead of proposing `look_for`).

### Steps 2–4 "after" sweep (2026-12-23)

Re-run of all 38 conversations after Step 2 (wrap-up notice + stream leak guard + window
image cap), Step 3 (tool-call digest + action/ref feedback), and Step 4 (configurable
local `12 / 10 / 16` vs. billed `4 / 5 / 8` loop limits + `compare_snapshot` changed-file
examples), with `clip_text_on_cpu=True` for `clip-search` and `--pause 8` on Gemini 2.5
Flash:

| Model | Engine & context | Passed (all 38) | Existing 33 | New 5 | Max rounds | Peak calls/rd | Max images/reply | Leaked replies | Wall time |
|---|---|---|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k (`-Comfy yes`) | 35 / 38 (+5) | 33 / 33 (+3) | 2 / 5 (+2) | 10 | 9 | 10 | 0 / 40 (-4) | 4m 33s |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | LM Studio, 64k | 28 / 38 (+4) | 28 / 33 (+4) | 0 / 5 | 8 | 3 | 10 | 0 / 40 (-4) | 5m 26s |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 8`) | 31 / 38 (+1) | 31 / 33 (+1) | 0 / 5 | 4 | 4 | 8 | 0 / 40 | 8m 34s |

Notes from the Steps 2–4 sweep:
- **Zero leaked-tag replies across all 120 replies (0/40 per model)** and **zero `error (tools)` endings** on any model (down from 8 leaked replies and 3 Gemini `error (tools)` failures in the baseline). Every model's existing-33 score improved (`+3`, `+4`, `+1`).
- **Raised local limits used immediately:** Qwen 4 hit **33/33** on existing conversations and passed two of the five new multi-step conversations ahead of Steps 5–14 (`near-dupes-video` in 5 rounds / 8 parallel `get_image` calls / 10 images in one `view_images` call; `ordered-browse` in 10 rounds). On `build-a-set` it also picked the exact four right images (`sa_02`, `sa_03`, `sb_02`, `sb_03`) using 9 parallel `get_image` calls, missing only the filter-scope check waiting on Steps 5–8. Gemma 4 passed `label-images` in 8 rounds and viewed 10 `ep01` frames and 5 `seq_clip` frames in single `view_images` calls.
- **Billed defaults unchanged:** Gemini 2.5 Flash stayed within `4` rounds, `4` calls/round, and `8` images/reply, confirming the billed safeguard (`4 / 5 / 8`).
- **`go-on` and `[Tools used: ...]` echo observation:**
  - In standalone `--only go-on` timing runs, Gemma 4 12B passed (`1/1`, 13.0 s, zero repeated Turn-1 calls, using `compare_snapshot`'s new `changed: [[image:4]] pip_03.png` directly) and Qwen 4 completed Turn 2 in one parallel round with zero repeats and zero echoes (15.1 s; missed only because `--only go-on` does not seed `captions_unchecked`).
  - In the full 38-conversation sweep, Gemma 4 completed all 4 checks in `go-on` with zero repeats and zero leaks but failed `DIGEST_ECHO_RE` by echoing `[Tools used: ...]` at the bottom of its reply; Gemini 2.5 Flash also echoed `[Tools used: ...]` on `go-on` (and skipped `get_image`), and Qwen 4 echoed `[Tools used: ...]` once on `content-groups-edit`. In Qwen 4's full-sweep `go-on`, Turn 1 omitted the snapshot id and `pip_03.png` from its wrap-up text, so Turn 2 re-ran `list_snapshots` and `compare_snapshot` before finishing all four checks cleanly. Because `[Tools used: ...]` sits inside `assistant` history turns, models occasionally mimic its format despite the prompt instruction.
  - **Follow-up re-check (2026-12-23, digest/feedback moved to top of next `user` turn and literal bracket markers dropped from `TOOLS_PROMPT`):** re-running `--only go-on,content-groups-edit` passed **2/2** on both Gemma 4 12B (LM Studio, 14.0 s `go-on`, 5.8 s `content-groups-edit`) and Qwen 4 35B-A3B Q8 (Strata 32k `-Comfy yes`, 12.8 s `go-on`, 7.0 s `content-groups-edit`), with Turn 2 finishing all three remaining checks in a single parallel round, zero repeated Turn-1 calls, zero `[Tools used: ...]` echoes, and zero leaks.

### Step 5 "after" sweep (2026-12-23)

Re-run after Step 5 (`ToolFilter.scores`, `count_images(filter_number, filter)` narrowing with conflict/privacy guards, look-for "no" filter numbering, `Image.filename` in `search`, and nesting error hints on top-level `ToolFilter` keys), with the new lazily seeded `narrow-filter` conversation (`39` conversations total; `clip_text_on_cpu=True` for `clip-search`; `--pause 8` on Gemini 2.5 Flash; Max tokens 16,000).

**Stage 1 (`--only narrow-filter` standalone):** passed **3 of 3** across all three models — Qwen 4 35B-A3B Q8 (`7.1 s`, 2 rounds, 0 errors), Gemma 4 12B (`18.0 s`, 3 rounds), and Gemini 2.5 Flash (`27.5 s`, 3 rounds after adding the `"filter"` nesting hint; first attempt before the hint put `subfolder`/`scores` at the top level).

**Stage 2 (full 39-conversation sweep):**

| Model | Engine & context | Passed (all 39) | Existing 33 | New 5 (Step 1) | `narrow-filter` | Max rounds | Peak calls/rd | Max images/reply | Leaked replies | Wall time |
|---|---|---|---|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k (`-Comfy yes`) | 36 / 39 | 33 / 33 | 2 / 5 | 1 / 1 | 6 | 9 | 10 | 0 / 41 | 4m 23s |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | LM Studio, 64k (`--parallel 1`) | 32 / 39 | 32 / 33 (+4) | 0 / 5 | 0 / 1 | 5 | 3 | 14 | 0 / 41 | 5m 00s |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 8`) | 31 / 39 | 30 / 33 | 0 / 5 | 1 / 1 | 4 | 4 | 8 | 0 / 41 | 9m 17s |

Notes from the Step 5 sweep:
- **Zero leaked-tag replies across all 123 replies (0/41 per model)** and **zero regressions on existing conversations:** Qwen 4 held **33/33**, Gemma 4 12B rose from 28/33 to **32/33** (+4, missing only `look-for-not`), and Gemini 2.5 Flash scored 30/32 on completed existing calls (1 transient 503 on `breakdown`, plus 1 transient 429 on `ordered-browse`).
- **Step 5 features exercised directly:** Qwen 4 Q8 passed `go-on` (in 2/1 rounds, 0 repeats, 0 echoes), `ordered-browse` (recovering immediately from the new `"filter"` nesting hint on `sample_captions`), and `narrow-filter` (`[[filter:10]]` + `add_label "sharp-clean" filter:10`), and used the new look-for `noes` links in `look-for-combine` to identify the exact two images `pip_00.png, pip_01.png` (excluding unanswered `pip_04` and `pip_05`, missing only a single filter link across three runs which awaits Step 8 `make_set`). Gemini 2.5 Flash passed `narrow-filter` cleanly in 3 rounds with zero tool errors and used `scores` on both folders in `build-a-set`. Gemma 4 12B passed `narrow-filter` standalone (`1/1`) and in the full sweep emitted `breakdown(by="look_for")` then skipped calling `count_images` (caught by Step 3's unissued-ref guard).

### Step 7 calibration and `near-dupes-video` trial (2026-12-23)

**Threshold calibration (read-only on `Anime-2000s` and `test2`):**
- `Anime-2000s` (9,952 video frames across 33 videos, 100% CLIP coverage): within-video
  at `0.96` found `372` groups / `454` extras (`826` grouped) in `0.06 s` with
  `max_group = 6` (`min_cos = 0.971`); `across_videos=True` over all 9,952 frames ran in
  `0.22 s` (`449` groups / `549` extras, `max_group = 6`). Visual inspection of 8 sampled
  pairs at `>= 0.96` (both within-video and across-videos) showed 8/8 true near-duplicates
  (with pHash distances `12–32`, all missed by `duplicate_threshold < 8`). At `0.95`,
  `[0.95, 0.96)` pairs turned mixed (~50% different shots/angles/characters) and `max_group`
  jumped from `6` to `16` within-video (`18` across-videos, `75` at `0.94`, `715` at `0.92`).
- `test2` (804 non-video images, 100% CLIP coverage): `0.96` found `3` groups / `3` extras
  (`0` drift, `0.00 s`); `[0.95, 0.96)` sampled pairs were `0/5` true near-duplicates.
- **Verdict:** `0.96` stands as the default `similarity_min`, with the analyst free to
  adjust it per call and warned whenever chaining drift occurs.

**Model trials (`--only near-dupes-video`) and real-dataset smoke check:**
- Passed **3 / 3** across all three trial models with `0` leaked tags and `0` invented refs
  (every model proposed `add_label "near-dup-extra" filter:2` covering the exact 3 extras
  `ep01_0002.png`, `ep01_0003.png`, `ep01_0005.png`):

| Model | Engine & context | Passed | Seconds | Rounds | Tool calls | Leaked |
|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k (`-Comfy yes`) | 1 / 1 | 8.4 s | 2 | `count_images`, `find_near_duplicates` | 0 / 1 |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | LM Studio, 64k (`--parallel 1`) | 1 / 1 | 9.3 s | 3 | `breakdown`, `count_images`, `find_near_duplicates` | 0 / 1 |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted | 1 / 1 | 8.1 s | 3 | `find_near_duplicates` (error), `count_images`, `find_near_duplicates` | 0 / 1 |

- Adding a brief `"call count_images first"` hint on `filter_number` eliminated Gemini's
  initial round-1 miss: on the throwaway real-dataset copy smoke check (`Anime-2000s`,
  466-image subfolder, Gemini 2.5 Flash), `count_images` →
  `find_near_duplicates({"filter_number": 1})` ran with `0` tool errors, returned `20`
  groups / `26` extras as `[[filter:2]]`, and proposed `add_label "near-dup-review"
  filter:2` whose preview count matched the gallery (`26`). Both local runs also ran after
  that hint with `0` tool errors.

### Step 8 "after" sweep (`make_set` and single-copy filter schema, 2026-12-23)

Re-run of all 39 conversations after Step 8 and its review fixes (`make_set` with
`all_of`/`any_of`/`none_of`, recursive look-for `"not"` safeguard over fixed sets,
`rank_by`/`random`, source-rank preservation, `take`/`take_percent`, `per`, detection- and
look-for-safe live-filter fast path, Step 5 refusal pointers, bounded nested set chip
descriptions, and dropping `sample_captions`'s inline `filter` so `_FILTER_SCHEMA` is sent
once), with `clip_text_on_cpu=True` for `clip-search` and Max tokens 16,000:

| Model | Engine & context | Passed (all 39) | Existing 33 | Step 1+5 (6) | `build-a-set` | `look-for-combine` | Max rounds | Leaked replies | Wall time |
|---|---|---|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k (`-Comfy yes`) | 39 / 39 (+3) | 33 / 33 | 6 / 6 | pass (5 rds) | pass (2 rds) | 5 | 0 / 41 | 3m 59s |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | LM Studio, 64k (`--parallel 1`) | 37 / 39 (+5) | 32 / 33 | 5 / 6 | pass (3 rds) | pass (2 rds) | 3 | 0 / 41 | 4m 25s |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 8` + transient retry) | 32 / 39 full (33 / 39 w/ retry)* | 30 / 33 | 2 / 6 full (3 / 6 w/ retry)* | fail (4 rds, retry)* | pass (3 rds, retry)* | 4 | 0 / 41 | 8m 31s |

\* On Gemini's full `--pause 8` sweep, 30/33 existing conversations and 2/6 Step 1+5
conversations (`go-on`, `near-dupes-video`) passed (`30 + 2 = 32`), `ordered-browse`
(awaiting Step 14) and `narrow-filter` (hit the 4-round billed cap) failed cleanly, and 2
conversations hit transient HTTP errors (`build-a-set` HTTP 503; `look-for-combine` HTTP
429). Retrying only those two transient errors passed `look-for-combine` (3 rounds, 4.4 s;
`30 + 3 = 33 / 39` across completed runs), while `build-a-set` spent round 2 passing
`scores` to `make_set` and round 4 calling `make_set(all_of=[4,5])`, exhausting its 4-round
billed cap (`error (tools)`) before it could act on the 0-match `any_of` hint (it had
passed in 2 rounds on the pre-fix Step 8 retry).

Notes from the post-fix Step 8 sweep:
- **Zero regressions on Existing 33 vs. Step 5 across all three models** (and **0/123
  leaked replies**):
  - **Qwen 4 35B-A3B Q8:** **39/39** (**33/33** existing, **6/6** Step 1+5, including
    `ordered-browse` via `get_image`, self-correcting `build-a-set` from `all_of` to
    `any_of` via the 0-match hint in 5 rounds).
  - **Gemma 4 12B:** **37/39** (**32/33** existing — only `label-images` failed, emitting
    two `add_label "one word"` cards instead of one — and **5/6** Step 1+5, passing
    `go-on`, `near-dupes-video`, `build-a-set`, `look-for-combine`, and `narrow-filter`;
    only `ordered-browse`, awaiting Step 14, failed). The earlier pre-fix drop (`28/33`)
    did not reproduce.
  - **Gemini 2.5 Flash:** **30/33** existing (matching Step 5; failing older conversations:
    `actions-check` [also emitted extra `score` actions], `look-for` [passed `"watermark"`
    as `"not this"`], and `context-gaps` [ran one `breakdown` instead of both `scores` and
    `duplicates`]).
- **Open Question 3 answered (12B usability):** Gemma 4 12B passed **5/5** built Decision
  25 conversations, passing `build-a-set` in 3 rounds (5 parallel `count_images` calls,
  then `make_set` with `any_of`, `none_of`, `rank_by`, `take=2`, `per="folder"`) and
  `look-for-combine` in 2 rounds.
- **Single-copy filter schema safe:** dropping `sample_captions`'s inline `filter` caused
  zero regressions on `tools`, `widened-filter`, or `label-filter` across all three models.
