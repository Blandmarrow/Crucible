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
