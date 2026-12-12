# Model trial results

**Status: living.** What the analyst trials found: the results table per model and date,
batch D's four-run results, and the observations that changed the prompt. Moved word for
word out of [trials.md](trials.md) on 2026-12-11, when that file outgrew its word budget;
it keeps how the trial script runs, what passes and the history recall trial. The family
hub is [../analyst.md](../analyst.md).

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
| 2026-12-06 | Gemini 2.5 Flash, phase 4e | 16,000 | pass | pass | pass | — | — | pass | — | — | fail | pass | — | Probe passed in 5.6 s. `actions-caption` wrote `caption_uncaptioned` with no finding id, which the parser then dropped (see § Observations) |
| 2026-12-06 | Qwen 3.8 27B, after the bare-action fix | 16,000 | pass | pass | pass | — | — | pass | — | — | pass | pass | — | In `tools` it proposed `caption_uncaptioned` unasked, and misread the captions it had fetched (see § Observations) |
| 2026-12-06 | Gemini 2.5 Flash, after the bare-action fix | 16,000 | pass | pass | pass | — | — | pass | — | — | pass | pass | — | Wrote the finding id this time, as `[[finding:uncaptioned]]` |
| 2026-12-08 | Qwen 4 35B-A3B, local (Strata, `qwen4-35b-a3b-ud-q4_k_xl`), 5b-5 | 4,096 | pass | pass | pass | — | — | pass | — | — | pass | pass | fail | Probe passed in 0.6 s. `actions-check` pushed back instead of proposing: a vision check on 16 px images would be weak, so upscale first, and it would add the action if asked again. No reply needed more than 471 tokens out |
| 2026-12-08 | Qwen 4 35B-A3B, Strata, four more runs | 16,000 | pass | pass | pass | — | — | pass | — | — | pass | pass | pass | 7 of 7 in each. About 1 to 3 s a reply. Unasked actions in `rank` and `tools` in most runs, and unasked notes (see § Observations); five failed tool calls, each retried correctly |
| 2026-12-10 | Gemini 2.5 Flash, batch C | 16,000 | pass | pass | pass | pass | pass | pass | — | — | pass | pass | pass | 9 of 9, probe passed in 6.7 s. `settings-set` proposed exactly the two values asked for; `settings-dismiss` proposed `dismiss short_captions` with the user's reason. No `set` or `dismiss` line in any other conversation |
| 2026-12-11 | Gemini 2.5 Flash, batch B | 16,000 | pass | pass | pass | pass | fail | pass | pass | pass | pass | pass | pass | 10 of 11, probe passed in 1.2 s. `filter-link` counted the uncaptioned images and cited `[[filter:1]]`; `breakdown` asked `by: "generated"` and kept the "no sign is not proof" caveat. `settings-dismiss` wrote `dismiss short_side`, a finding that does not exist, which the parser dropped (it passed on 2026-12-10). In `breakdown` it also cited `[[filter:1]]`, a number that chat never gave out, which stays plain text. It called `count_images` unasked before both actions it proposed |
| 2026-12-11 | Qwen 4 35B-A3B, Strata, after batch B | 16,000 | pass | pass | pass | pass | pass | pass | pass | pass | pass | pass | pass | 11 of 11, probe passed in 0.4 s, 24 s for the run. Unasked actions or notes in `rank` and `actions-caption`, and a tool call before most replies. Its `filter-link` reply answered twice across two tool rounds and named the wrong two files as uncaptioned (see § Observations). Two failed tool calls, each retried correctly |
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
are `edit-trigger` asking whether "pipfox" replaces the notes' "pip" (see § Observations).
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

## Observations

- **Gemini names tools that do not exist** ("Image Review", "Image Editor"). The system
  prompt tells it to suggest Crucible's tools but never lists them, and the finding cards'
  fix buttons are the real ones. Qwen 3.8 27B pointed at "the card" instead. Since M12
  phase 3a the prompt names the fix pages and points at the cards
  ([chat.md](chat.md) § The system prompt). Gemini's re-run on it named no invented page;
  Qwen has not been re-run.
- **Under a billed provider's default privacy, the analyst cannot see the goal or the
  notes.** It asked what the goal was although one was set. That is the default working as
  designed, and `docs/analyst-context.md` § What gets sent says what the analyst cannot know
  under it.
- **A model leaves out a finding id that adds nothing.** Gemini 2.5 Flash wrote
  `caption_uncaptioned` alone, the action that takes one finding, and the parser dropped
  the line. Since phase 4e the parser reads an action named alone as its one finding, and
  still drops one that takes several (`score`, `move_to_rejects`), since which was meant
  would be a guess; the prompt also asks for the id even when there is only one
  ([actions.md](actions.md) § The block).
- **A model proposes an action nobody asked for.** Qwen 3.8 27B ended its `tools` reply with
  `caption_uncaptioned` although the user asked only what it noticed, and in the same reply
  said the two uncaptioned images were the two with one-word captions, which they are not.
  The prompt says to suggest an action only when the user wants that finding fixed; the
  card asks before anything runs, so an unasked proposal costs a Reject click. Qwen 4
  35B-A3B does it more often: `rank` ended with a `score` or `caption_uncaptioned` proposal
  in most of its 2026-12-08 runs, and several replies proposed a note nobody asked for.
- **A model can put a filter field at the top of the tool arguments.** Qwen 4 called
  `sample_captions({"search": "forest"})` once, where `search` belongs inside `filter`; the
  tool answered "search: Extra inputs are not permitted", and the model called it again
  correctly in the same reply. Strict arguments plus a readable error are enough here.
- **A model can decline an action it judges weak.** Qwen 4's first `actions-check` reply
  argued that checking captions against 16 px images proves little, which is true of the
  synthetic dataset, and asked before proposing. Four later runs proposed it at once, so
  the trial counts it as variance and the prompt is unchanged.
- **A model can answer twice in one reply.** Qwen 4's `filter-link` reply (2026-12-11) wrote
  an answer with its first `count_images` call, called the tool again, and wrote a second
  answer; the reply keeps both rounds' text, so the user reads the answer twice. Both named
  `pip_03.png` and `pip_04.png` as the uncaptioned pair, which they are not: the model
  guessed names the count does not give, where `sample_captions` would have. Once only, and
  the `[[filter:1]]` chip it cited opens the right two.
- **A smaller model is more literal.** Gemma 4 12B answered only what was asked: no unasked
  proposal, note or tool call in eleven conversations, where Qwen 4 adds them in most runs.
  Its `note-decision` and `settings-set` replies were the block alone, with no words around it.
- **A model can write an action as a tool call.** Qwen 4 put `add_label` in its own
  tool-call syntax in a reply's text (`<tool_call><function=add_label>…`) in three of
  eight `label-finding` runs before D4, and Gemma 4 12B once called `add_label` as a real
  tool, which the loop answered as unknown before Gemma wrote the block. Since D4 the
  section says an action is not a tool; Qwen did it in none of four runs after.
- **A label count is a dead end without a filter number.** `breakdown` by label counts
  each label's images but numbers no filter, and Qwen 4 Q4 stopped there in two of four
  `label-remove` runs, writing `filter` with no number or one never given out. Since D4,
  with a label action and tools on, the section names `count_images` with a labels filter.
- **Told of numbers it cannot get, a model sends the user for one.** In D4's live check a
  model not yet probed, so offered no tools, was still told of filter and image numbers;
  Qwen 4 Q8 told the user to search the gallery and "paste the number back", which never
  resolves. Since D4 the section offers findings alone without tools, and the same turn
  sent the user to the gallery to label by hand.
- **A model can disown a number it was given.** History carries no tool results, so Qwen 4
  Q4, seeing its own earlier `[[filter:1]]` with nothing behind it, said it had made it up.
  Since D4 the tools prompt says the numbers still hold; the replay looked the images up
  again instead.
- **"Do not ask first" made Qwen worse.** Gemma 4 12B's misses are mostly a question
  ("Would you like me to add the label?") where the block was asked for. A line telling the
  model to write the block rather than ask cost Qwen 4 Q8 seven passes: it twice said
  "here's the action" and wrote none, and moved `label-finding` to a filter or image list
  (covering the right images, but not naming the finding). It was not kept, and Gemma's
  asking costs the user only a turn.
- **LM Studio's loaded context decides the speed.** A model loaded at a 128k context did not
  fit beside other programs in the GPU's memory and ran many times slower; the trials need
  about 6,200 tokens in and 16,000 out at most, so a 32k context is enough.
- **More `filter:3` examples pulled a finding to a filter.** Batch E added four actions whose
  lines name `filter:3`; Qwen 4 Q8 then counted the short-captions finding's images with
  `count_images` and labelled `filter:1`, the right two images but not the finding asked
  for, in all four `label-finding` runs, where in D4's it named the finding four of four.
  One line ("When the user names a finding, write its id…") brought it back to three of
  four and cost Gemma nothing.
- **A model reaches for `all` on any action when the user says "every image".** With `all`
  offered only to the caption edits, Gemma 4 12B wrote `remove_label "draft" all` in four of
  eight `label-remove` runs, which the parser dropped. The label actions take `all` since,
  and Gemma's `label-remove` then passed four of four.
- **A model may think a merge needs the target to exist.** Gemma 4 12B refused two of eight
  `edit-merge` runs because no caption had "field" yet; "the second may be a tag no caption
  has yet" in the action's line fixed it, four of four after.
- **A conflict with the notes draws a question, sometimes in the wrong block.** Asked to add
  "pipfox" while the notes say "pip" comes first, both models asked once in four which they
  meant; Qwen 4 put its `add_trigger_word` line in a `crucible-notes` fence that time, where
  nothing reads it. The question is fair, so the trial keeps the conflict and counts it.
