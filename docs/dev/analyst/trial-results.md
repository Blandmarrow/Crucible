# Model trial results

**Status: living.** What the analyst trials taught: the observations that changed the
prompt, each with the runs behind it. The dated run records, the results table per model
and date and each batch's runs, are [trial-runs.md](trial-runs.md), split out on 2026-12-15
when this file outgrew its word budget. It was itself moved word for word out of
[trials.md](trials.md) on 2026-12-11; that file keeps how the trial script runs, what passes
and the history recall trial. The family hub is [../analyst.md](../analyst.md).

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
