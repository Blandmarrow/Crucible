# "Look for X": the measurement

**Status: living.** M12 batch G's first step, G1: whether a CLIP text search ranks the images
that show a detail ("a sword") near the top, and whether a vision model's yes/no answer finds
them, measured before any app code, as phase 5a measured before the caption check
([caption-agreement.md](caption-agreement.md)). The user's rulings are decision 21's batch G
amendment ([../decisions/21-dataset-analyst-followup-actions.md](../decisions/21-dataset-analyst-followup-actions.md));
the family hub is [../analyst.md](../analyst.md). G1 is paused halfway, at the user's call
of 2026-12-14: § What is left.

## The harness

`backend/scripts/look_for.py` is an offline harness in the manner of `caption_agreement.py`,
whose helpers it imports. It opens the database through a `mode=ro` URI and never writes it.
Every step saves as it goes and resumes:

```text
python -m backend.scripts.look_for pick   --db DB --dataset NAME --captioned-only --name ALIAS --work DIR
python -m backend.scripts.look_for build  --db DB --dataset NAME --captioned-only --name ALIAS --work DIR
python -m backend.scripts.look_for rank   --db DB --dataset NAME --captioned-only --name ALIAS --work DIR
python -m backend.scripts.look_for ask    --name ALIAS --work DIR --base-url URL --model M [--thinking --sample 150]
python -m backend.scripts.look_for review --name ALIAS --work DIR --stratified --ref "ask-ALIAS-<ref model>*.json"
python -m backend.scripts.look_for report --names A B --work DIR --runs "ask-*.json" --judged J --stratified
```

**The work folder holds captions and file paths, so it never goes in the repo**: the run uses
the git-ignored `.claude/local/look-for/`. `details.json` there, written by hand after `pick`,
is the detail list: a phrase, its synonyms, and whether the captions mention it.

**It asks the app's own question.** The question and its read are
`backend/ml/yes_no_logprobs.py`'s, with no temperature sent. A 400/422 drops the thinking-off
fields only if the plain retry then goes through, and a cut-off is asked again at four times
the token cap, as the caption check does (`services/caption_check.py`). An answer still cut
off is left out of the scoring. CLIP is the app's `build_clip_vit_l14`. Stored vectors are
used where present, and computed ones are cast to float16 as the app stores them.

**An Opus review before any result** found the first draft's metrics too kind to the models.
Its fixes, all in before any judgement:
- the uncaptioned details' sample is weighted;
- the agreed pairs are audited too, in the full-review mode;
- cut-offs are handled as the app handles them;
- the review page keeps earlier judgements;
- a run's cache refuses to resume under other settings.

## The test set

Two datasets from the rig's production database, read-only:

| Set | Images | Captions | Labels | CLIP vectors |
|---|---|---|---|---|
| `test2` | 804, the captioned frames of Anime-2000s | imported prose, **not hand-reviewed** | none to speak of | stored, all 804 |
| Warcraft | 661 captioned | hand-reviewed but for the 65 undead ones | partial: VFX on 81, Gore on 24 | none; computed here |

**The computed vectors match the stored ones**: eight `test2` images encoded here scored a
cosine of 1.0000 ± 0.0001 against their stored vectors.

**Fifteen details, approved by the user** before anything ran, each asked on both sets. A rare
detail in one set still tests false yeses there. Caption hits (`test2` / Warcraft):

| Detail | Hits | Detail | Hits | Detail | Hits |
|---|---|---|---|---|---|
| blood | 68 / 54 | a hat or helmet | 111 / 16 | armor | 22 / 135 |
| a sword | 73 / 30 | a necklace | 49 / 53 | a beard | 72 / 84 |
| a gun | 72 / 1 | an earring | 20 / 50 | a tail | 14 / 79 |
| glasses | 154 / 5 | a cape or cloak | 28 / 22 | fire | 27 / 13 |

The uncaptioned ones are a watermark or logo, a signature, and glowing magic effects (with
the VFX label counted only for drawing Qwen's sample).

## The bar and the review

The pass mark is the amendment's, fixed before the run. CLIP passes if, for at least 3 of
every 4 details with 5 or more positives, the top 20% of its ranking holds at least 90% of the
true matches. A vision model passes if, pooled over the captioned details, it catches at least
80% of the true matches and says yes to at most 5% of the rest. A detail whose top 20% cannot
hold 90% of its positives, being too common, is left out of the CLIP verdict.

**The review is 100 images, stratified** (rulings 8 to 10 of the amendment). Gemma's run left
about 1,900 images where it and the captions disagreed, or on the uncaptioned details, against
the user's limit of 100. Gemma's answers define the strata, and per dataset the user judges:
- **25 images where Gemma said yes and the caption is silent.** These give how often its
  extra yeses are real. That stratum held 400 pairs on `test2` and 334 on Warcraft, and it
  decides the false-yes rate.
- **15 where Gemma said no and the caption says yes.** These give how often the caption, not
  Gemma, was wrong. That stratum held 152 and 134, and it decides recall.
- **10 of Gemma's yeses on the uncaptioned details**, from 124 and 149: their precision.

Each rate is scaled up to its stratum, with a 95% Wilson interval. The pairs Gemma and the
caption agree on are taken as right, so recall is an upper bound for matches the captions
left out. CLIP is scored both against the captions and against the expected truth those rates
give.

## The runs so far

| Run | Questions | Unsure | Cut off | Median per question |
|---|---|---|---|---|
| Gemma 4 31B, thinking off (LM Studio), every image, `test2` | 12,060 | 0 | 0 | 0.23 s |
| Gemma 4 31B, the same, Warcraft | 9,915 | 0 | 0 | 0.30 s |
| Qwen 4 Q8, thinking (Strata), sample, `test2` | 2,250 | 0 | 0 | 1.09 s |
| Qwen 4 Q8, the same, Warcraft | 20 of 2,250 (the dry run) | 0 | 0 | 1.02 s |

Qwen 4 Q8 runs through Strata with vision on at a 32k context, thinking on, on a seeded
sample: per detail, the images with a caption or label hit (up to 50) plus random others up
to 150. That is 2,250 questions per set. No answer needed the cut-off retry: Qwen 4 thinks
briefly enough for this question that it took about 1 s, not the 3 s planned.

**Before the review, CLIP looks far from the bar.** Scored against the captions alone, only 2
of 12 details on `test2` (blood and a gun) and none of 11 on Warcraft hold 90% of their matches
in the top 20%, and even the top 50% often misses a fifth or more. The review can move these
numbers, since some caption hits are wrong, but a gap this wide is unlikely to close. If it
holds, G's design changes: CLIP would order the vision model's queue rather than cut it.

## What is left

G1b, in order:
1. Start Strata with Qwen 4 Q8 (vision on, 32k) once the GPU is free.
2. Resume Qwen's Warcraft sample: the same `ask` command, which picks up from the cache.
3. Run `review --stratified` per set, with Gemma's run as `--ref`.
4. Ask Qwen the 100 review images with `ask --extra-keys review-<set>-keys.txt`.
5. The user judges the two pages and exports `judgements.json`.
6. Run `report --stratified`, copy its numbers into a new look_for_report.md beside the script, and
   record the user's verdict here and in the amendment.
