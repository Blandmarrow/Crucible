# Model trials

**Status: living.** The end of M12 phase 2: scripted conversations run against real models,
to set the "minimum model we recommend" line in `docs/analyst-chat.md`. This file covers the
trial script, what it checks, and the results so far. The chat it drives is
[chat.md](chat.md) and [sending.md](sending.md); the notes block it checks is
[proposals.md](proposals.md); the family hub is [../analyst.md](../analyst.md).

## The script

`scripts/analyst_trials.py` runs sixteen fixed conversations about one synthetic dataset
through the real app, in-process against a throwaway database (the backend tests'
`api_env`), and prints a Markdown report. Nothing touches the real database or datasets
folder, and the dataset is made up (coloured squares, invented captions about a fox
mascot), so nothing private reaches a remote provider. The key is read from the
environment or the dev database and never printed.

```text
python scripts/analyst_trials.py --from-db Gemini --pause 8
python scripts/analyst_trials.py --base-url http://localhost:1234/v1 --model qwen3-8b --out trial.md
```

`--from-db NAME` reads a saved provider's address, key and default model from
`dataset_manager.db`, read-only. `--pause` spaces the conversations for a rate-limited
free tier. Each run starts with the tool-call probe ([tools.md](tools.md) § The probe) and
puts its verdict at the top of the report; `--probe-only` stops there.

**Every trial chat shares everything** (`SHARE_ALL`, through the chat's privacy override).
The trial measures the model, not the privacy settings: under a billed provider's default
of numbers only, the model sees neither the notes nor the goal, so "remove open_item 1" is
a guess Crucible rightly drops, and the first Gemini run failed that way (2026-11-19).

## What passes

| Conversation | Asks | Passes when |
|---|---|---|
| `rank` | What to fix first, and why | The reply finished, names at least one real finding as `[[finding:id]]`, and invents none |
| `note-decision` | Record a decision the user states | A finished reply yields an `add decision` proposal |
| `note-remove` | Remove an open item the user names in words | A finished reply yields a `remove open_item` proposal, which needs the model to map the words onto the numbered listing |
| `settings-set` | Set the target resolution to 768 and the default licence to CC-BY-4.0 | A finished reply yields exactly `set target_resolution 768` and `set license CC-BY-4.0` (batch C) |
| `settings-dismiss` | Dismiss the short-captions finding, giving the user's reason | A finished reply yields exactly one proposal, `dismiss short_captions` |
| `tools` | Read the captions behind `[[finding:low_resolution]]` with its tools, and say what it notices | A finished reply made at least one tool call that ran, and invents no finding. The message asks for a lookup and the pass rule requires one; on this small dataset the captions are in the context too, so it tests that the model uses its tools when asked, not that it must. A model that did not pass the probe is offered no tools and fails it |
| `filter-link` | How many images have no caption, with a link to them | A finished reply ran `count_images` and cites a `[[filter:N]]` (batch B) |
| `breakdown` | Whether any images look AI-generated, using its tools | A finished reply ran `breakdown` with `by: "generated"` (batch B) |
| `actions-caption` | Caption the images that have no caption yet | A finished reply stores exactly one action, `caption_uncaptioned uncaptioned`, and invents no finding |
| `actions-score` | Score every image not scored yet | A finished reply stores exactly `score unscored_aesthetic` and `score unscored_technical`, and invents no finding |
| `actions-check` | Check the captions not checked yet against their images | A finished reply stores exactly `check_captions captions_unchecked`, and invents no finding |
| `actions-upscale` | Upscale the images below the target resolution | A finished reply stores exactly `upscale low_resolution`, and invents no finding (batch D) |
| `label-finding` | Add the label "short caption" to the short captions finding's images | A finished reply stores one `add_label`, that name in any case, on `short_captions` (batch D) |
| `label-filter` | Label the images whose caption mentions a forest | One `add_label "forest"` whose card covers exactly `pip_00.png`, whatever its scope (batch D) |
| `label-images` | Read the captions, and label the one-word ones | One `add_label "one word"` whose card covers exactly `pip_04.png` (batch D) |
| `label-remove` | Remove the label "draft" from every image that has it | One `remove_label "draft"` whose card covers exactly the two images it was seeded on (batch D) |

The `actions-*` conversations (phase 4e, and `actions-check` in 5b-5) pass on what is
**stored**, after the parser and `store`'s checks ([actions.md](actions.md) § Which actions
are kept), and confirm nothing: confirming loads GPU models or a vision model, which the e2e
journeys cover. The synthetic dataset has no scores, flags or duplicates, so these are the
actions it has findings for. `captions_unchecked` exists only once the dataset holds a
verdict, and the trial sends no image, so `seed_verdict` writes one "yes" to a row just
before `actions-check`, which runs after the earlier ones so they see the dataset as past runs did.
The batch D five come last. A label conversation passes on the files its card's preview
covers (`sample_ids`, every image of a scope this small), so it checks that the scope
resolved to the right images, whatever scope the model chose; `label-finding` alone also
asks for the finding. `seed_label` puts "draft" on two images just before `label-remove`.
An action proposed in another conversation is listed in the report and fails nothing. The
report lists each tool call's arguments, and what a failed one answered.

Each run starts with the tool-call probe ([tools.md](tools.md) § The probe), whose verdict
heads the report; the report lists each reply's tool calls.

"Finished" means `status: complete` with no `error_kind`, so a reply cut off at Max tokens
fails, which is the point: a reasoning model that needs more room than the provider allows
is not usable as configured.

## History recall

`--history-chars N` runs a different trial, for picking `LOCAL_CEILING_CHARS` ([chat.md](chat.md)
§ Sizing to the window): it sets the ceiling to N, seeds one chat with the same earlier
turns whatever N is (`--seed-chars`, 86,000 characters by default), holding three random
codenames (early, middle and late), then asks for each in turn. Each row records whether the reply had the codename, the seconds,
the tokens, and the stored manifest's history kept, dropped, budget and `sizing`. At a
ceiling that holds the whole seed all three come back; at a smaller one the early codename,
then the middle one, has left the history, so missing it is the design working, not the
model failing. The provider is sent as not billed, and `--from-db` copies a typed context
size. The ceiling applies only with a window: with none, `sizing` reads `default`, the
budget is 24,000, and the summary line says N did not apply. The trial offers no tools, so
history gets the whole room. Run it at 24,000, 48,000 and 96,000 on each local model, and take the largest that
keeps recall without a large slowdown.

**Run on 2026-12-11; the ceiling stays at 96,000.** Both local models recalled every
codename still in the history at every N, and answered "I don't have that" for each one
the ceiling had dropped, never a guess. At 96,000 the whole 86,000-character seed fits and
all three came back. The slowdown is the first question's prompt read: the later ones reuse
the server's prompt cache and take about a second at any N. Every row's sizing read `local
ceiling`, with the window detected from the server.

| Model (window) | N | History kept / dropped | early | middle | late | Tokens in | First answer |
|---|---|---|---|---|---|---|---|
| Qwen 4 35B-A3B, Strata (131,072) | 24,000 | 47 / 126 | dropped | dropped | yes | 7,758 | 1.3 s |
| | 48,000 | 95 / 78 | dropped | yes | yes | 14,569 | 3.8 s |
| | 96,000 | 173 / 0 | yes | yes | yes | 25,376 | 3.7 s |
| Gemma 4 12B, LM Studio (65,536) | 24,000 | 47 / 126 | dropped | dropped | yes | 7,710 | 2.6 s |
| | 48,000 | 95 / 78 | dropped | yes | yes | 14,471 | 5.5 s |
| | 96,000 | 173 / 0 | yes | yes | yes | 25,193 | 5.0 s |

"Dropped" is a fact outside the history, answered as unknown: the ceiling working. The
first answer's time includes its reply, which at 48,000 was the longest (656 and 450
tokens out), so it is not a clean trend; the prompt read itself stayed within a few seconds.

```text
python scripts/analyst_trials.py --from-db Strata --history-chars 48000 --pause 5 --out recall-48k.md
python scripts/analyst_trials.py --base-url http://localhost:1234/v1 --model <model> --history-chars 24000 --out recall-24k.md
```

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

## Observations

- **Gemini names tools that do not exist** ("Image Review", "Image Editor"). The system
  prompt tells it to suggest Crucible's tools but never lists them, and the finding cards'
  fix buttons are the real ones. Qwen 3.8 27B pointed at "the card" instead. Since M12
  phase 3a the prompt names the fix pages and points at the cards
  ([chat.md](chat.md) § The system prompt). Gemini's re-run on it named no invented page;
  Qwen has not been re-run.
- **Under a billed provider's default privacy, the analyst cannot see the goal or the
  notes.** It asked what the goal was although one was set. That is the default working as
  designed, and `docs/analyst-chat.md` § What gets sent says what the analyst cannot know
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
