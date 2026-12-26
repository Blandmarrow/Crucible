# Model trial runs

**Status: living.** Active dated run records for the analyst trials (Decision 25 Step 5
onward, from 2026-12-23). New trial results go here and, when they change the advice, update
the user doc's model line. Earlier December runs (2026-12-20 through Decision 25 Steps 2–4,
including the 29-conversation sweep, Stage 5 visual search, wrap-up probe, and 38-conversation
baseline) live in [trial-runs-2026-12.md](trial-runs-2026-12.md); earlier M12 runs (2026-11
through Batch G, 2026-12-15) live in [trial-runs-m12.md](trial-runs-m12.md). How the trial
script runs and what passes is [trials.md](trials.md); what the runs taught (§ Observations)
is [trial-results.md](trial-results.md); the family hub is [../analyst.md](../analyst.md).

## Step 5 "after" sweep (2026-12-23)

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

## Step 7 calibration and `near-dupes-video` trial (2026-12-23)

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

## Step 8 "after" sweep (`make_set` and single-copy filter schema, 2026-12-23)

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

## Step 14 ordered browsing (`ordered-browse` trial, 2026-12-24)

Run of `--only ordered-browse` after Step 14 (`video_order` in `_apply_image_ordering`,
`sort_by` / `sort_order` on `view_images`, and compact cap-aware `list_images`), Max tokens
16,000, tool-call probe and vision check passed on both models:

| Model | Engine & context | Passed | Seconds | Rounds | Images | Tool calls | Leaked |
|---|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k (`-Comfy no`) | 1 / 1 | 4.9 s | 2 | 5 | `list_images` (error on `filter_number: 0`), `breakdown(by="video_frames")`, `list_images(sort_by="video_order")`, `view_images(sort_by="video_order", limit=5)` | 0 / 1 |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 4`) | 1 / 1 | 7.2 s | 4 | 5 | `count_images`, `list_images(sort_by="video_order")`, `view_images(sort_by="video_order")` (pages 1–2) | 0 / 1 |

Both models naturally adopted `list_images` and `view_images` with `sort_by="video_order"`
and listed all five `clip_seq.mp4` frames in exact chronological order with every colour
named accurately — cutting Qwen 4 from 10 rounds (five `get_image` lookups in Step 4) down
to 2 rounds, and fixing Gemini 2.5 Flash's earlier alphabetical-order failure.

## Real image token counts (`scripts/measure_image_tokens.py`, 2026-12-25)

Measured real `prompt_tokens` (`tokens_in`) deltas against `IMAGE_TOKENS = 1,000`
(`backend/services/analyst_images.py`, matching `yes_no_call.IMAGE_TOKENS`) using
Crucible's exact `encode_data_url` + `stream_chat` pipeline with synthetic patterned RGB
images and `[[image:N]]` text labels (~5 tokens per label; 5.4 at 16 due to two-digit
numbers). Cells show **pixels-only** (`total` including `[[image:N]]` in parentheses):

| Model & engine | 256×256 | 512×512 | 1024×1024 | 1024×576 (16:9) | 682×1024 (2:3) | 2048×2048 | 1024×1024 ×4 / ×8 / ×16 (total/img) |
|---|---:|---:|---:|---:|---:|---:|---|
| Gemini 2.5 Flash (Hosted) | 1,089 (1,094) | 1,089 (1,094) | **1,089** (1,094) | 1,100 (1,105) | 1,107 (1,112) | 1,089 (1,094) | 1,094 / 1,094 / 1,094 |
| Qwen 3.8 27B dense (llama.cpp 2.89 CUDA12) | 67 (72) | 259 (264) | **1,027** (1,032) | 579 (584) | 675 (680) | **2,119** (2,124) | 1,031 / 1,031 / 1,032 |
| Qwen 3.8 Flash (Strata 0.1.73, 64k) | 66 (71) | 258 (263) | **1,026** (1,031) | 578 (583) | 674 (679) | 1,026 (1,031) | 1,031 / 1,031 / 1,031 |
| Qwen 4 35B-A3B Q8 (Strata 0.1.76, 32k) | 66 (71) | 258 (263) | **291** (296) | 278 (283) | 296 (301) | 291 (296) | 296 / 296 / 296 |
| Gemma 4 12B QAT (llama.cpp 2.89 CUDA12) | 85 (89) | 125 (129) | **260** (264) | 256 (260) | 264 (268) | 260 (264) | 263 / 263 / 264 |

Findings:
- **Strictly linear across batch size:** per-image tokens stayed flat from 1 to 4, 8, and
  16 images on every model, with zero batch overhead beyond the ~5-token `[[image:N]]`
  label.
- **At default `max_image_px = 1024`, `IMAGE_TOKENS = 1,000` is a close fit:** within
  +3%–11% of the heaviest models (Qwen 3.8 27B/Flash at ~1,031–1,032 on 1:1 and 583–680
  on 16:9/2:3; Gemini 2.5 Flash at ~1,094–1,112 flat across all sizes), and ~3.3×–3.8×
  conservative on Qwen 4 (Strata, capped at ~291 pixel tokens) and Gemma 4 12B (capped at
  ~260 pixel tokens).
- **One under-estimate case at `max_image_px = 2048`:** Qwen 3.8 27B on llama.cpp / LM
  Studio scales by pixel area (`~1 token / 32×32 px`) up to **2,119 pixel tokens**
  (`2,124` total — **212%** of `1,000`) at 2048×2048, whereas Strata capped Qwen 3.8 Flash
  at 1,026 and Qwen 4 at 291, and Gemini/Gemma stayed flat. Raising a llama.cpp provider's
  `max_image_px` to `2048` on a 32k context can therefore send ~2× more image tokens than
  `IMAGE_TOKENS = 1,000` reserves.

## Prompt diet and on-demand `get_guide` sweep (2026-12-26)

Full 41-conversation sweep (`39` existing plus lazily appended `recaption-rewrite` and
`set-threshold`) after Phase A (deduplicated `actions.prompt_section`, trimmed
`TOOLS_PROMPT`, tightened `_FILTER_SCHEMA` and tool descriptions) and Phase B
(`backend/services/analyst_guides.py` + `get_guide(topic)` tool moving `recaption` and
`content_groups` block syntax out of the always-sent system prompt when tools are on).
Fixed overhead (static system prompt + all tool schemas with vision) dropped from **40,807
chars (~10,201 tokens)** to **29,222 chars (~7,305 tokens)** (-28.4%, ~2,900 tokens saved
on every turn), Max tokens 16,000:

| Model | Engine & context | Passed (all 41) | Existing 39 | New 2 (`recaption`, `threshold`) | Expected `get_guide` | Unprompted `get_guide` | Round-1 `rank` `tokens_in` | Leaked replies | Wall time |
|---|---|---:|---:|---:|---:|---:|---:|---:|---:|
| Qwen 4 35B-A3B Q8 (`qwen4-35b-a3b-ud-q8_k_xl`) | Strata, 32k (`-Comfy yes`) | 37 / 41 | 35 / 39 | 2 / 2 | 3 / 3 | 1 (`actions-caption`) | 8,579 | 0 / 43 | 4m 33s |
| Gemma 4 12B (`google/gemma-4-12b-qat`, Q4_0) | llama.cpp 2.89 CUDA12, 64k (`--parallel 1`) | 37 / 41 | 35 / 39 | 2 / 2 | 3 / 3 | 0 | 7,590 | 0 / 43 | 3m 19s |
| Gemini 2.5 Flash (`models/gemini-2.5-flash`) | Hosted (`--pause 8`) | 36 / 41 | 34 / 39 (+2 vs Step 8) | 2 / 2 | 3 / 3 | 0 | 8,320 | 0 / 43 | 8m 56s |

Additional check — **`--no-tools` inline fallback** (`rank`, `actions-caption`,
`content-groups-create`, `recaption-rewrite`) on Qwen 4 35B-A3B Q8: **4 / 4 passed**
(`0 / 4` leaked), confirming unprobed models still receive full inline `crucible-recaption`
and `crucible-content-groups` syntax.

Notes from the 2026-12-26 sweep:
- **Zero `get_guide` failures across all three models:** every model called `get_guide` on
  all 3 expected conversations (`content-groups-create`, `content-groups-edit`,
  `recaption-rewrite`), with 0 unprompted calls on Gemma 4 12B and Gemini 2.5 Flash (and 1
  harmless call on `actions-caption` for Qwen 4, which still passed).
- **Zero leaked-tag replies across all 129 replies (`0 / 43` per model).**
- **Two-checkpoint catch during Phase A:** the Phase A trial on Qwen 4 caught two prompt
  wording issues before Phase B — `set_threshold` needed an explicit `(no scope — applies
  globally)` note (otherwise Qwen 4 appended `all`), and opening `TOOLS_PROMPT` with
  `count_images` without carving out existing findings pulled `actions-check` and
  `label-finding` toward `filter:1`. Fixing both restored `set-threshold` (3/3 models) and
  `label-finding` (3/3 models).
- **Qwen 4 misses (4 of 41) were variance, not guide failures:** `content-groups-edit`
  called `get_guide` + `breakdown` in parallel in 1 round and wrote the exact
  `update_content_groups` patch, failing only for adding an unsolicited `score` action;
  `ordered-browse` got all 5 frames/colours in exact order in 2 rounds but cited
  `[[finding:uniform]]` in a disclaimer; `build-a-set` built the exact 4-image `[[filter:5]]`
  in 2 rounds and omitted the final label block; `actions-check` used `filter:1` instead of
  `captions_unchecked`.
- **Gemma 4 12B passed 6 / 6 Decision 25 multi-step cases** (including `ordered-browse`),
  plus 2 / 2 new cases, with 0 unprompted guide calls.
- **Gemini 2.5 Flash rose to 34 / 39 on the existing 39** (up from 32 / 39 [33 / 39 with
  transient retries] in Step 8) and 36 / 41 overall, passing `content-groups-edit` cleanly
  within its 4-round billed cap.
