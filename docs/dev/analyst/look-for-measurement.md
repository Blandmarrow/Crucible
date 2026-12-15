# "Look for X": the measurement

**Status: living.** M12 batch G's first step, G1: whether a CLIP text search ranks the images
that show a detail ("a sword") near the top, and whether a vision model's yes/no answer finds
them, measured before any app code, as phase 5a measured before the caption check
([caption-agreement.md](caption-agreement.md)). The user's rulings are decision 21's batch G
amendment ([../decisions/21-dataset-analyst-followup-actions.md](../decisions/21-dataset-analyst-followup-actions.md));
the family hub is [../analyst.md](../analyst.md). G1 is done: the user gave the verdict on
2026-12-15 (§ The verdict), and the report's numbers are
`backend/scripts/look_for_report.md`.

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

`--judged` is looked for as given, then in the work folder, and **a file in neither place
stops the report**. It used to read as "nothing judged": the first G1b report came out with
every judged count at 0 before that was caught (2026-12-15). A file that exists but judges
no image of the sets named stops it too, and each stratified section says how many
judgements apply to its set. To ask only chosen pairs, as
for a model added after the review, give `ask` `--sample 0 --extra-keys FILE`.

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

**The first review is 100 images, stratified** (rulings 8 to 10 of the amendment); two later
rounds went past that limit (§ Three rounds of review). Gemma's run left about 1,900 images
where it and the captions disagreed, or on the uncaptioned details, against the user's limit
of 100. Gemma's answers define the strata, and per dataset the user judges:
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

## The runs

| Run | Questions | Unsure | Cut off | Median per question |
|---|---|---|---|---|
| Gemma 4 31B, thinking off (LM Studio), every image, `test2` | 12,060 | 0 | 0 | 0.23 s |
| Gemma 4 31B, the same, Warcraft | 9,915 | 0 | 0 | 0.30 s |
| Qwen 4 Q8, thinking (Strata), sample and review pairs, `test2` | 2,283 | 0 | 0 | 1.11 s |
| Qwen 4 Q8, the same, Warcraft | 2,278 | 0 | 0 | 0.48 s |
| Qwen3.8-Flash-Next IQ4_XS, thinking off (Strata), the same sample and judged pairs, `test2` | 2,283 | 0 | 0 | 0.51 s |
| Qwen3.8-Flash-Next, the same, Warcraft | 2,278 | 0 | 0 | 0.59 s |

The two sampled runs ask the same seeded sample: per detail, the images with a caption or
label hit (up to 50) plus random others up to 150, 2,250 questions per set, plus the judged
pairs the sample missed. No answer needed the cut-off retry. Qwen 4's Warcraft run had the
card to itself, so its medians are not comparable across the two sets. Flash-Next was added
on 2026-12-15 at the user's call, after Qwen 4's result; its thinking-on answers to the
first 269 judged pairs only are kept aside and are not in the report, since a run that saw
only the hard pairs would skew the estimates.

## Three rounds of review

The user judged 311 pairs, past the 100 that ruling 8 capped the review at, each round at
the user's go (ruling 11 in the amendment):
1. **Gemma's strata, 100 pairs**, as § The bar and the review describes.
2. **Qwen 4's lone answers, 169 pairs.** The first report failed Qwen 4 only on assumed
   truth: its yes on a pair Gemma and the caption both called no counted as false unseen.
   The user judged every one of them, 61 on `test2` and 85 on Warcraft (59 and 82 once the
   unclear ones are left out), plus its 23 lone noes on agreed-yes pairs (one unclear).
3. **Flash-Next's lone answers, 42 more pairs**, the rest being already judged. Flash-Next
   made 33 lone yeses on `test2` and 42 on Warcraft, against Qwen 4's 61 and 85.

The report takes a judged pair as its own truth, so the lone answers of both models are
measured, not assumed. The stratum rates still come from the first 100 only, since the
later rounds were picked by a model's answer and are no random sample of a stratum. That
leaves the rates sound: every pair the later rounds judged is one Gemma and the caption
agreed on (AY or AN), so the YN, NY and UY pairs not yet judged are still the rest of a
random sample.

## The rules the user judged by

Set while judging, each applied the same way every time. The test behind all of them is
whether the user would want the image under that phrase in a label:
- **Anime glasses glare is not "glowing magic effects"**: no.
- **A glow from a bullet impact**: no if it can be placed as one, unclear if it cannot be
  told from magic in a still image.
- **A trench coat is not "a cape or cloak"**: no, or unclear when it cannot be told.
- **A written word is not the thing**: a fire alarm reading "fire" is not fire.
- **A moustache alone is a beard**, as the detail's synonyms count it; sideburns alone are
  not, and sideburns joined to chin or jaw hair are.
- **A girdle is armor only when it is metal or plated.**

## The results

Against the bar (`backend/scripts/look_for_report.md` has the full tables). Gemma's row is
estimated over its whole population; the two Qwen rows are the report's approximation over
their sample, with a range that carries only the two stratum rates' intervals, not the
approximation's own error:

| Model | `test2` recall / false yes | Warcraft recall / false yes | Verdict |
|---|---|---|---|
| Gemma 4 31B, thinking off | 93.0% / 1.7% | 93.0% / 2.0% | **pass** on both |
| Qwen3.8-Flash-Next, thinking off (approximate) | 89.7% / 4.7% (3.7 to 5.6%) | 90.2% / 6.2% (5.1 to 7.2%) | pass `test2`, fail Warcraft |
| Qwen 4 Q8, thinking (approximate) | 89.7% / 7.0% (6.0 to 8.0%) | 89.6% / 9.0% (8.1 to 9.9%) | fail on both |
| CLIP, top 20% | 0 of 12 details | 0 of 9 details | fail on both |

The counts in the bullets below and the 27B table are hand counts over the work folder's
runs and judgements, not lines of the report.

- **Qwen 4's lone yeses were mostly wrong**: 12 of 59 real on `test2`, 5 of 82 on Warcraft.
  It finds as much as Flash-Next, but sees details that are not there.
- **Flash-Next sits on the line.** It finds as much as Qwen 4 (the two differ on 114 `test2`
  pairs and each finds about 18.7 expected matches the other misses) with about a third fewer
  false yeses. Both its rates are near 5%, and the stratum intervals behind them are wide.
- **Gemma's recall is a little high.** Its numbers assume the agreed pairs are right; the
  later rounds found 19 true matches among its and the caption's agreed noes (12 on `test2`, 7 on
  Warcraft), so
  its recall is nearer 91.7% on `test2` and 92.0% on Warcraft. It still passes. Of the 31 agreed-yes pairs judged
  (picked by another model's no), 12 were wrong: a selected sample, so not scaled up.
- **The uncaptioned details:** of Gemma's yeses, 4 of 9 were real on `test2` and 10 of 10 on
  Warcraft. The misses were mostly glasses glare under "glowing magic effects".
- **CLIP is far from the bar.** For most details its top 20% holds 35 to 75% of the matches.

**Qwen 3.8 27B, dense, on the judged pairs only** (added at the user's call after the
verdict, through LM Studio, thinking on; kept aside like Flash-Next's first answers, so not in
the report). Of the 299 judged pairs not marked unclear, by the model whose disagreement
picked them; a model scores badly on its own group by design:

| Model | Gemma's 95 | Qwen 4's 163 | Flash-Next's 41 | True matches found, of 91 | Yes on a true no, of 208 |
|---|---|---|---|---|---|
| Gemma 4 31B | 60 | 140 | 33 | 62 | 37 |
| Qwen 4 Q8 | 71 | 23 | 33 | 66 | 147 |
| Flash-Next | 68 | 126 | 8 | 71 | 77 |
| Qwen 3.8 27B | 67 | 105 | 30 | 69 | 75 |

On the two groups neither picked, Flash-Next is right on 194 of 258 and the 27B on 172; of
the 172 true noes there, the 27B says yes to 66 and Flash-Next to 47. It has no verdict: that
needs a sampled run and a review of its lone answers. **Served by LM Studio it ignores the
thinking-off fields**: with them, all 3 questions of a first try were cut off at the
thinking-off cap and its retry, so it ran with thinking on, at a mean of 2.5 to 2.8 s a
question.

## The verdict

**By the user, 2026-12-15**, recorded in the amendment as ruling 12:
- **Gemma 4 31B with thinking off is the model that passes**, on both sets.
- **Flash-Next is on the line**: it passes `test2` and fails Warcraft.
- **Qwen 4 Q8 fails** on false yeses on both sets.
- **CLIP fails, so it orders the vision check's queue and never cuts it**: the vision check
  runs on every image. At Gemma's pace that is about 3 to 4 minutes per detail for 800
  images.

## What it leaves open

- **Why the Qwen models say yes more easily than Gemma.** One check gives no sign that the
  size of the active model or the engine explains it: the dense Qwen 3.8 27B, in LM Studio
  like Gemma, did no better than Flash-Next, which activates about 3B weights per token and
  ran in Strata. That check covers the judged pairs only, which other models picked, and the
  27B ran with thinking on where Flash-Next ran with it off. All three Qwen models lean
  towards yes; whether that is the family, the quantization, thinking or the question's
  wording for them is not measured.
- **"Glowing magic effects" is a weak phrase for still images**, as the glasses glare shows.
  G2 may want a way to rule things out, or clearer wording than the bare phrase.

## The "not this" check (G2d)

Ruling 14 left the question with "not this" unmeasured. On 2026-12-15 Gemma 4 31B, thinking
off, in LM Studio, was asked about "glowing magic effects" twice per image, the plain
question and the one with "Do not count {exclude}." (`yes_no_logprobs.look_for_question`),
on two sets: every `test2` image whose G1 answer read "yes" (113, eight of them judged; one
of them leaned no by its log-odds, hence 112 in the first row below),
and, as a control, G1's Gemma yeses on Warcraft images labelled VFX (62, true matches). The
plain answers matched G1's to the last digit of their log-odds, so the setup was G1's. The
work folder holds the answers (`notthis-gemma31*.json`); the script was a scratch one.

| "Not this" | `test2` yeses | Judged false fixed | Judged true kept | Warcraft VFX kept |
|---|---|---|---|---|
| none | 112 of 113 | 0 of 5 | 2 of 2 | 62 of 62 |
| "glare on glasses" | 82 | 1 of 5 | 2 of 2 | 61 of 62 |
| "glowing eyes or glasses" | 48 | 5 of 5 | 1 of 2 | 58 of 62 |

- **The sentence works, and the model takes it literally.** The judged false yeses were not
  glare: they are glowing eyes behind glasses, a stylised glow, so "glare on glasses" caught
  one of five and "glowing eyes or glasses" all five.
- **It removes true matches that look the same.** The true `test2` yes it lost shows ghouls
  with glowing purple eyes, and the four Warcraft losses are glowing eyes too, which the VFX
  label counts as magic. The exclusion did what it said; the truth itself splits glowing
  eyes both ways.
- **So the advice is about wording, not a new feature**: write what the wrong yeses in the
  trial actually show, and check the trial again, since anything matching it goes,
  wanted or not. The user guide says so (`docs/look-for.md`).
