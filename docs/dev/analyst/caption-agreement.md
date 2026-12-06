# Caption–image agreement

**Status: living.** M12 phase 5a: the measurement of whether a model can tell a caption that
describes its image from one that does not. No app code came of it yet; 5b, the job and the
finding, waits on the user's ruling. This file covers the harness, the test set, the results
and what they mean for 5b. The plan and its rulings are in
[../analyst-plan/README.md](../analyst-plan/README.md) § Phase 5; the family hub is
[../analyst.md](../analyst.md).

## The harness

`backend/scripts/caption_agreement.py` is an offline harness in the manner of `style_gate.py`
(`docs/dev/quality/style-evaluation.md`). It reads the dev database through a `mode=ro`
URI and never writes it. It runs in three steps; `build` and the VQAScore scoring resume
where they stopped:

```text
python -m backend.scripts.caption_agreement build  --dataset NAME --work DIR --provider Gemini
python -m backend.scripts.caption_agreement score  --work DIR --method fgclip2-large --fgclip2-path SNAPSHOT
python -m backend.scripts.caption_agreement report --work DIR --review "says no"
```

**The work folder holds the dataset's captions and file paths, so it never goes in the
repo**: the run used one under the git-ignored `.claude/local/`. Only the numbers are
committed, in `backend/scripts/caption_agreement_report.md`.

**Third-party code is read before it runs.** Long-CLIP's module comes from a checkout of
`github.com/beichenzbc/Long-CLIP` at commit `3966af9`, outside the repo, and only
`model_longclip.build_model` and the tokenizer are imported; the checkpoint is loaded with
`torch.load(weights_only=True)`, never through the repo's own `load`. FG-CLIP 2 runs its
snapshot's `modeling_fgclip2.py` under `trust_remote_code`; both of its Python files were
read first (torch, torchvision and transformers imports only; the network calls are in
docstrings).

**Both are Apache-2.0, code and weights, as read on 2026-12-06**: Long-CLIP's GitHub repo
has the LICENSE file and its Hugging Face weights carry the tag with an empty card; FG-CLIP 2
is the same (`github.com/360CVGroup/FG-CLIP`, `qihoo360/fg-clip2-*`), but its card adds that
"certain datasets and checkpoints" keep their own licences without naming them. Neither has a
non-commercial clause. Read them again before any 5b ships a download. The pinned revisions:

| Model | Revision |
|---|---|
| `BeichenZhang/LongCLIP-L` | `f7ead1bafa68ee36e3469b8bdcdba404c09952ab` |
| `qihoo360/fg-clip2-base` | `430fbc8a912c86fd4de601381b6245a0edab22f0` |
| `qihoo360/fg-clip2-large` | `4d1d5dc35c716902f07c172dbfc23b82a7bc6bf3` |

## The test set

One dataset of 804 film frames, every one captioned in imported prose (median 158 CLIP
tokens), the only dataset in the dev library with enough captions. Each image is paired with:

- its own caption (`true`);
- a random other image's caption (`random`);
- the caption of its nearest neighbour by stored DINO vector, from a different shot
  (`near`; median cosine 0.64);
- for 100 images, its caption after Gemini 2.5 Flash changed one visible detail (`edit`).

**The edit kinds are assigned in rotation**, about 17 each of colour, side, count, object,
clothing and action. Left to choose, Gemini made 30 of its first 40 edits colour changes,
the detail CLIP-type models handle best, so that first set was discarded. A hand-read sample
showed clean one- or two-word changes ("right" to "left", "Three" to "Four"), with a few
clumsy ones ("left half" to "three halves") that can only make a method look better.

## The bar

Set in the plan before the run, so the numbers could not move it: a method is worth building
only if (1) its true caption beats its own edit at least 0.8 of the time, (2) at least three
times chance of the edits land in the lowest 5% when hidden among the other true captions,
and (3) the user finds at least half of its lowest 15 true captions really wrong.

## The results

AUC is the chance a true pair outscores a wrong one. "Paired win" is part 1. "Edits in the
lowest 5%" is part 2: the 100 edits hidden among the other true captions (704, or 702 for
VQAScore, whose two cut-off answers drop out), counting how many land in the lowest 40;
chance is 5.

| Method | AUC random | AUC near | Paired win | Edits in the lowest 5% |
|---|---|---|---|---|
| CLIP ViT-L/14 (the baseline, 77 tokens) | 0.981 | 0.836 | 0.67 | 5 |
| Long-CLIP L (248 tokens) | 0.992 | 0.882 | 0.74 | 4 |
| FG-CLIP 2 base (196 tokens) | 0.997 | 0.942 | 0.75 | 7 |
| FG-CLIP 2 large (196 tokens) | 0.997 | 0.940 | 0.77 | 11 |
| VQAScore, `qwen3.8-27b` thinking | — | — | **0.86** (0.725 as a flag) | **37** |

The rows are whole-caption scores, each model's best by AUC and paired win. The one
exception: Long-CLIP scored sentence by sentence put 11 edits in the lowest 5%, against 4
whole. VQAScore was asked only about the true and edited captions, so it has no swap AUCs.
The `random` pairs never take a caption from the same shot, as `near` never does: 75 of the
first build's did, and were redrawn before these numbers.

**The CLIP-type models fail the bar.** They tell a caption from another image's almost
perfectly, but one wrong detail barely moves them, and the spread between images drowns what
it does move. Scoring each sentence alone, keeping the lowest or the lowest against that
sentence's mean over all images, cut every paired win to 0.51 to 0.58. Left versus right is
their blind spot: Long-CLIP preferred the wrong side (0.24).

**VQAScore passes part 2 outright; parts 1 and 3 turn on how its score is read.**

- **Its answers look like a flag.** Not one of 902 answers fell between 0.05 and 0.95. It
  said no outright to 45 of the 100 edits, and to 11 of 802 true captions. By kind it caught
  colour 12 of 16, count 10 of 17, clothing 8 of 16, side 8 of 17, object 4 of 17 and action
  3 of 17.
- **Part 1 passes only if the decimals count.** Every true caption got yes (0.99998 or
  more). Of the 55 edits that also got yes, the true caption scored higher in 41, by a
  difference in the fifth decimal place or smaller; 41 of 55 by chance has odds of about 1 in
  5,500, so the difference is signal. Counted, paired win is 0.86. Read as yes or no, with
  yes against yes a tie, it is 0.725, below the bar.
- **Part 2 is robust**: 37 of the lowest 40 are edits, and even ordering the "no" answers
  worst-case would leave 29.
- **Part 3, the user's review** (2026-12-06), covered the 11 true captions it said no to. Six
  were really wrong: two named the wrong character, which also added details that character
  has; one got an action wrong, one a background, one the pose and state of a figure, one
  the hand. Two describe things that are absent ("no visible architecture"), two are unclear
  (a colour in dim light, a shirt against the uniform over it), and one is only vague. That is
  six to eight of 11. The bar as written asks about the lowest 15, which adds the four lowest
  captions it said yes to; the user read them too and found no fault in any.
- **Speed:** a median of 2.7 s per question and 270 thinking tokens, under an hour for the
  dataset. Two questions never got an answer: the model thought until the 4,096-token cap,
  about 39 s each.

**The verdict: VQAScore passes, narrowly** (the user's ruling of 2026-12-06, the plan's
ruling 5). The score is read as written, the probability of yes with its decimals, since the
bar was set on the score before the run and reading it as yes or no came after the results.
Part 1 is 0.86 and part 2 is 37. Part 3 is 8 of 15 exactly at the bar: the six clear
mistakes and the two captions describing absent things, which the user's review called
incorrect. Without those two it fails.

**What the four clean captions show**: the decimals order an image's own captions, but they
do not point to bad captions across a dataset. Only the "no" answers do.

## What 5b would need to know

- **Thinking models must be supported**: local models that think first (Qwen, for one) are common.
  LM Studio returns `logprobs` only for answer tokens, so a short `max_tokens` gives an empty
  answer and `null` probabilities; the harness gives 4,096 tokens and reads the first answer
  token that is yes or no. Gemma 4 turns thinking off with `reasoning_effort: "none"`;
  `qwen3.8-27b` ignores it and `/no_think`.
- **A token cap needs an "unsure" result**, not a silent skip: two of 904 questions ran it out.
- **Negations confuse the question.** "Does this image show: … no visible architecture?" is
  a flag the captioner earned, but it is a different finding from a wrong detail; ask
  differently, or report it apart.
- **Word the finding as "may not match", not "wrong"**: one flag of 11 was only vague wording.
- **Show the "no" answers as the finding, and store the log-odds of yes.** The "no" answers
  are what found real mistakes (six to eight of 11); the lowest "yes" answers were clean, so
  they are no list of suspects. The log-odds keep the order part 1 rests on, for sorting
  within the finding and for measuring again.
- **Measure again before shipping**: one model, one dataset, and part 3 passed by the
  smallest margin. A second model (Gemma 4 31B answers without thinking, in about 2 s) or a
  second dataset is 5b's first step.
- **FG-CLIP 2 could carry a second, fast check**: a caption that belongs to another image
  (AUC 0.94 against a similar image's caption), which a sidecar out of step after a rename
  would produce. It answers a different question and would need its own bar.
- **Cost grows with the dataset**: under an hour for 800 images and roughly 10 hours for
  10,000, at this run's 3 to 4 s per question on average, with the LLM server and the GPU
  busy throughout.
