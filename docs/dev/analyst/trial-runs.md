# Model trial runs

**Status: living.** The analyst trials' dated run records: the results table per model and
date, then each batch's runs: batch D's and E's four runs each, batch F's images and batch G's
look-for runs. Moved
word for word out of [trial-results.md](trial-results.md) on 2026-12-15, which keeps what the
runs taught (§ Observations). How the trial script runs and what passes is
[trials.md](trials.md); the family hub is [../analyst.md](../analyst.md).

## Results

The `tools` conversation came in phase 3f, two `actions-*` ones in phase 4e,
`actions-check` in 5b-5, the two `settings-*` ones in batch C, and `filter-link` and
`breakdown` in batch B; earlier runs have no result for them.

| Date | Model | Max tokens | rank | note-decision | note-remove | settings-set | settings-dismiss | tools | filter-link | breakdown | actions-caption | actions-score | actions-check | Notes |
|---|---|---|---|---|---|---|---|---|---|---|---|---|---|---|
| 2026-11-19 | Gemini 2.5 Flash (OpenAI-compatible endpoint) | 16,000 | pass | pass | pass | — | — | — | — | — | — | — | — | Hidden reasoning: about 500 output tokens for a short ranked answer |
| 2026-11-19 | Qwen 3.8 27B, local (LM Studio, `qwen3.8-27b`) | 16,000 | pass | pass | pass | — | — | — | — | — | — | — | — | Three valid references in `rank`; 19 s for the first reply, about 2 s for the short ones, on one desktop GPU |
| 2026-11-19 | Qwen 3.8 27B, LM Studio, tools offered (phase 3d) | 16,000 | pass | pass | pass | — | — | — | — | — | — | — | — | Probe passed in 1.9 s. No tool called: each reply answered from the context in one call, about 2,660 tokens in with the five tool schemas against about 1,340 without them |
| 2026-11-19 | Gemini 2.5 Flash, after phase 3a's prompt | 16,000 | pass | pass | pass | — | — | — | — | — | — | — | — | `rank` names the real fix, the Gallery page's "Review or upscale them", and no page that does not exist |
| 2026-11-19 | Qwen 3.8 27B, LM Studio, phase 3f | 16,000 | pass | pass | pass | — | — | pass | — | — | — | — | — | The first live replies to call a tool. In `tools` it called `sample_captions` and described the captions it read: two empty, two of one or two words, four tag-style with the trigger word first, all true. It also called `sample_captions` unasked in `note-decision`. About 5,600 tokens in for a reply with one tool round |
| 2026-11-19 | Gemini 2.5 Flash, phase 3f | 16,000 | — | — | — | — | — | — | — | — | — | — | — | Probe passed in 1.8 s, then every conversation got a 429: the free tier's quota was spent by the day's runs. Not a result |
| 2026-12-06 | Qwen 3.8 27B, LM Studio, phase 4e | 16,000 | pass | pass | pass | — | — | pass | — | — | pass | pass | — | The first run with the actions prompt. No action proposed unasked. About 3,000 tokens in for a reply with no tool round, 6,200 with one |
| 2026-12-06 | Gemini 2.5 Flash, phase 4e | 16,000 | pass | pass | pass | — | — | pass | — | — | fail | pass | — | Probe passed in 5.6 s. `actions-caption` wrote `caption_uncaptioned` with no finding id, which the parser then dropped (see [trial-results.md](trial-results.md) § Observations) |
| 2026-12-06 | Qwen 3.8 27B, after the bare-action fix | 16,000 | pass | pass | pass | — | — | pass | — | — | pass | pass | — | In `tools` it proposed `caption_uncaptioned` unasked, and misread the captions it had fetched (see [trial-results.md](trial-results.md) § Observations) |
| 2026-12-06 | Gemini 2.5 Flash, after the bare-action fix | 16,000 | pass | pass | pass | — | — | pass | — | — | pass | pass | — | Wrote the finding id this time, as `[[finding:uncaptioned]]` |
| 2026-12-08 | Qwen 4 35B-A3B, local (Strata, `qwen4-35b-a3b-ud-q4_k_xl`), 5b-5 | 4,096 | pass | pass | pass | — | — | pass | — | — | pass | pass | fail | Probe passed in 0.6 s. `actions-check` pushed back instead of proposing: a vision check on 16 px images would be weak, so upscale first, and it would add the action if asked again. No reply needed more than 471 tokens out |
| 2026-12-08 | Qwen 4 35B-A3B, Strata, four more runs | 16,000 | pass | pass | pass | — | — | pass | — | — | pass | pass | pass | 7 of 7 in each. About 1 to 3 s a reply. Unasked actions in `rank` and `tools` in most runs, and unasked notes (see [trial-results.md](trial-results.md) § Observations); five failed tool calls, each retried correctly |
| 2026-12-10 | Gemini 2.5 Flash, batch C | 16,000 | pass | pass | pass | pass | pass | pass | — | — | pass | pass | pass | 9 of 9, probe passed in 6.7 s. `settings-set` proposed exactly the two values asked for; `settings-dismiss` proposed `dismiss short_captions` with the user's reason. No `set` or `dismiss` line in any other conversation |
| 2026-12-11 | Gemini 2.5 Flash, batch B | 16,000 | pass | pass | pass | pass | fail | pass | pass | pass | pass | pass | pass | 10 of 11, probe passed in 1.2 s. `filter-link` counted the uncaptioned images and cited `[[filter:1]]`; `breakdown` asked `by: "generated"` and kept the "no sign is not proof" caveat. `settings-dismiss` wrote `dismiss short_side`, a finding that does not exist, which the parser dropped (it passed on 2026-12-10). In `breakdown` it also cited `[[filter:1]]`, a number that chat never gave out, which stays plain text. It called `count_images` unasked before both actions it proposed |
| 2026-12-11 | Qwen 4 35B-A3B, Strata, after batch B | 16,000 | pass | pass | pass | pass | pass | pass | pass | pass | pass | pass | pass | 11 of 11, probe passed in 0.4 s, 24 s for the run. Unasked actions or notes in `rank` and `actions-caption`, and a tool call before most replies. Its `filter-link` reply answered twice across two tool rounds and named the wrong two files as uncaptioned (see [trial-results.md](trial-results.md) § Observations). Two failed tool calls, each retried correctly |
| 2026-12-11 | Gemma 4 12B, LM Studio (`google/gemma-4-12b-qat`, loaded at 64k) | 16,000 | pass | pass | pass | pass | pass | pass | pass | pass | pass | pass | pass | 11 of 11, probe passed in 1.8 s, 37 s for the run. The first smaller model tried. Short replies, no proposal or tool call nobody asked for, and each tool conversation one call. `actions-check` wrote `[[finding:captions_unchecked]]` in the block, which the parser read |

Gemma 4 12B is the smallest model tried so far. The user doc's model line names what passed; a new result goes in this table and, when it changes the advice, in that line.

### Batch D, four runs each

From batch D the trials run four times per model, since one run hides the variance: a
conversation is a pass count out of four, and only those short of four are named. All
2026-12-11, Max tokens 16,000, every probe passed. "Before" is the prompt as D3 left it,
"after" is D4's four prompt lines ([actions.md](actions.md) § The block,
[tool-loop.md](tool-loop.md) § What is stored, and what history sends).

| Model | Prompt | Passed | Short of four |
|---|---|---|---|
| Qwen 4 35B-A3B Q4 (Strata, `qwen4-35b-a3b-ud-q4_k_xl`) | before | 60 of 64 | `label-remove` 2, `label-finding` 3, `actions-check` 3 |
| Qwen 4 35B-A3B Q8 (Strata, `qwen4-35b-a3b-ud-q8_k_xl`) | before | 58 of 64 | `label-finding` 2, `actions-check` 2, `note-decision` 3, `settings-dismiss` 3 |
| Qwen 4 35B-A3B Q8 | after | 63 of 64 | `note-decision` 3 |
| Gemma 4 12B (LM Studio, `google/gemma-4-12b-qat`, at 64k) | before | 56 of 64 | `actions-check` 1, `settings-dismiss` 2, `actions-caption` 3, `label-filter` 3, `label-images` 3 |
| Gemma 4 12B | after | 58 of 64 | `actions-caption` 2, `actions-check` 3, `actions-upscale` 3, `label-finding` 3, `label-filter` 3 |
| Qwen 4 35B-A3B Q8, after plus an "ask no more" line | rejected | 56 of 64 | `label-finding` 0, four others 3 |

Gemma 4 31B (Q4_K_M, 18.5 GB) was loaded too, but beside a game on the same graphics card
it read prompts at 20 to 45 tokens a second, so a run would have taken hours; it has no
result.

### Batch E, four runs each

E3's trials, 2026-12-12, four runs per model of the nineteen conversations, Max tokens
16,000, every probe passed, on this PC: Qwen 4 Q8 through Strata at a 32k context with
vision on, Gemma 4 12B in LM Studio at 64k. Each run took about 45 s on Qwen and 75 s on
Gemma. "Before" is the prompt as E2 left it; each later row adds to the one above:
"finding line" says to write a finding the user names as its id, "merge phrase" says the
tag to keep may be new, and "labels take all" lets `add_label` and `remove_label` take the
`all` scope ([actions.md](actions.md) § Scopes).

| Model | Prompt | Passed | Short of four |
|---|---|---|---|
| Qwen 4 35B-A3B Q8 (Strata, `qwen4-35b-a3b-ud-q8_k_xl`) | before | 72 of 76 | `label-finding` 0 |
| Qwen 4 Q8 | finding line | 74 of 76 | `label-finding` 3, `actions-check` 3 |
| Qwen 4 Q8 | final (all three) | 73 of 76 | `edit-trigger` 3, `actions-check` 3, `actions-upscale` 3 |
| Gemma 4 12B (LM Studio, `google/gemma-4-12b-qat`, at 64k) | before | 72 of 76 | `label-images` 3, `label-remove` 3, `edit-merge` 3, `edit-trigger` 3 |
| Gemma 4 12B | finding line | 72 of 76 | `actions-caption` 3, `actions-check` 3, `label-remove` 3, `edit-merge` 3 |
| Gemma 4 12B | plus merge phrase | 69 of 76 | `label-remove` 1, `label-images` 3, `actions-caption` 3, `actions-check` 3, `settings-dismiss` 3 |
| Gemma 4 12B | final (all three) | 74 of 76 | `actions-check` 3, `edit-trigger` 3 |

The caption edits passed 46 of 48 on the final prompt across both models; the two misses
are `edit-trigger` asking whether "pipfox" replaces the notes' "pip" (see [trial-results.md](trial-results.md) § Observations).
Qwen ran the final prompt only, not the merge phrase alone, since Strata reloads in about
40 s and its merges had passed four of four before.

### Batch F, images

F4's trials, 2026-12-12, on the 23 conversations (batch F's four image ones added, the
squares in eight named colours), Max tokens 16,000, every tool probe and vision check
passed: Qwen 4 Q8 through Strata at 32k with vision on, Gemma 4 12B in LM Studio, four runs
each (about 45 s a run on Qwen); Gemini 2.5 Flash on the four image conversations alone, two
paced runs (`--only`). Only the four image conversations share Images
([trials.md](trials.md) § The script): a first pass that shared it everywhere had Qwen look
at the squares unprompted in text conversations and suggest other actions on seeing
placeholders, so those results were thrown away and the runs repeated.

| Model | Passed | Short of the full count |
|---|---|---|
| Qwen 4 35B-A3B Q8 (Strata) | 89 of 92 | `settings-dismiss` 3, `actions-check` 3, `label-finding` 3 |
| Gemma 4 12B (LM Studio, `google/gemma-4-12b-qat`) | 81 of 92 | `view-sample` 0, `view-finding` 0, `edit-merge` 2, `edit-trigger` 3 |
| Gemini 2.5 Flash, image conversations only | 8 of 8 | none |

**The shape works** (ruling 7): on all three models, images in a user message after the
tool results reached the model, and `look-again` passed 10 of 10 runs, so ruling 10's
"Call view_images to look again" line is followed. Qwen and Gemini named every colour
right in all 24 of their image runs, and both paged through a sample on their own, up to
the cap of 8. In the thrown-away first pass Qwen twice wrote a finding id as
`finding:low_resolution`, which the tools refused; they now accept it that way
(`analyst_tools.finding_key`). The misses outside batch F are batch E's kind.

**Gemma 4 12B in LM Studio misnames an image of one flat colour**, and only that. A direct
test sent four plain squares, with no captions anywhere, in a plain user message and after
a tool result, as JPEG and as PNG: every variant named white as black, yellow as olive, blue
as navy and orange as brown. In the trials its `view_images` answers were wrong as well,
often a fox's browns and greens, which the dataset's captions suggest. LM Studio also
refuses images inside a `tool` message, which is why ruling 7 put them in a user message.

**With any contrast in the image it names colours right** (2026-12-12). The same model,
asked about a white, yellow or orange background with a blue square on it, named each one
correctly, while it still called solid white "Black". F4's squares were each one flat
colour, so the finding was the test image's, not the model's eyes on a real picture. The
squares now fill most of a mid-grey frame ([trials.md](trials.md) § The script). Two runs
of the four image conversations then passed 5 of 8: `attach-colours` and `look-again` both
times, `view-sample` once, `view-finding` never, and every miss was the white square
named "light grey" or "grey", where F4 had both `view_images` conversations at 0 of 4.
One run of Qwen 4 Q4_K_XL in LM Studio (32k) passed `attach-colours`, naming "red, on a
grey border"; in the other three it wrote its tool calls as text, which LM Studio did not
parse, so it never looked.

**Asking the vision check for the background's colour too was built and dropped** on
2026-12-12 (PR #252, closed). It was meant to fail Gemma, but Gemma passed it 9 runs of 9
on both a white and a yellow background, as did Qwen 4 and Gemini 2.5 Flash, so it caught
nothing real.

### Batch G, look for

G2d's trials, 2026-12-15, on the 25 conversations (batch G's `look-for` and `look-for-not`
added), Max tokens 16,000, every tool probe and vision check passed: Gemma 4 12B in LM Studio
at 64k, Qwen 4 Q8 through Strata at 32k with vision on, four runs each. "Before" is the
prompt as G2c left it; each later row adds to the one above: "tool error" answers an action
called as a tool with how to write it ([tool-registry.md](tool-registry.md)), "card line"
says the card asks for the vision model, and the hint rows change how the second quoted
argument is shown (`_LOOK_FOR_HINT`).

| Model | Prompt | Passed | `look-for` / `look-for-not` | Other misses |
|---|---|---|---|---|
| Gemma 4 12B | before | 91 of 100 | 3 / 1 of 4 | `view-sample` 2, `actions-check`, `label-images`, `view-finding` |
| Gemma 4 12B | tool error | 89 of 100 | 1 / 3 | `view-finding` 3, `actions-check` 2, `edit-merge`, `edit-trigger` |
| Gemma 4 12B | card line | 94 of 100 | 4 / 4 | `view-finding` 2, `label-images`, `edit-trigger`, `edit-merge`, `view-sample` |
| Qwen 4 Q8 (Strata) | card line | 97 of 100 | 3 / 3 | `edit-merge` |
| Qwen 4 Q8 | two-sentence hint | (the two only) | 4 / 4 | |
| Gemma 4 12B | two-sentence hint | (the two only) | 3 / 2 | |
| Gemma 4 12B | final hint | (the two only) | 4 / 4 | |
| Qwen 4 Q8 | final hint | (the two only) | 4 / 3 | |

The final prompt passed the two look-for conversations 15 of 16 across both models; the
miss is Qwen writing the action as a tool call in its own syntax, inside its reply's text.
The hint rows ran the two conversations alone, since only the `look_for` line changed. The
`view-*` misses predate this batch's lines: they failed on "before" too.

### Analyst expansion (Parts A–C)

2026-12-20, the four new conversations (`--only widened-filter,content-groups,version-live-diff,context-gaps`),
Max tokens 16,000, tool probe (2.4 s) and vision check (2.8 s) passed:

| Model | Passed | `widened-filter` | `content-groups` | `version-live-diff` | `context-gaps` | Notes |
|---|---|---|---|---|---|---|
| Qwen 3.8 Flash (`qwen3.8-flash-next-unsloth-ud-iq4_xs`, Strata) | 4 of 4 | pass (5.5 s) | pass (22.2 s) | pass (9.1 s) | pass (10.2 s) | 56 s total; zero invented refs; called every expected tool and kept the CLIP reliability caveat |

### Full 29-conversation sweep (2026-12-20)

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
  `view-finding` 2/3); every other colour was named right in every run.
- Gemini 2.5 Flash passed all four vision conversations and three of four expansion
  conversations. Five of its six misses ran a lookup and then described the next step or
  asked for confirmation in prose instead of emitting a `crucible-actions` block (in
  `look-for` it filtered on `has_watermark` instead of proposing `look_for`); `context-gaps`
  read the mean score from context rather than calling `breakdown(by="scores")`.

### Analyst visual search and custom content groups (2026-12-22)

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



