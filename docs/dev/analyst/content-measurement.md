# Content balance: the measurement

**Status: living.** M12 batch H's first step, H1: whether spherical k-means over the stored
CLIP vectors gives groups a person calls one kind of content, and whether names taken from
the captions fit them, measured before any app code, as G1 measured "look for X"
([look-for-measurement.md](look-for-measurement.md)). The user's rulings are decision 21's
batch H amendment
([../decisions/21-dataset-analyst-content-balance.md](../decisions/21-dataset-analyst-content-balance.md));
the family hub is [../analyst.md](../analyst.md). H1a (this harness, the groupings, the
timing and the sheet) and H1b (the judging and the verdict) are done. **CLIP failed on
`test2` and passed on Warcraft** (§ The result), and the user chose a smaller batch H: the
parts a person reads with their own eyes, without the findings or the chat's view. The
report's numbers are `backend/scripts/content_groups_report.md`. On 2026-12-17 DINOv2 and
SigLIP vectors were measured the same way and neither beat CLIP (§ Other vectors).

## The harness

`backend/scripts/content_groups.py` is an offline harness in the manner of `look_for.py`,
and torch-free. It opens the database through a `mode=ro` URI and never writes it:

```text
python -m backend.scripts.content_groups group  --db DB --dataset NAME [--captioned-only] [--vectors-npz F] --name ALIAS --work DIR
python -m backend.scripts.content_groups sheet  --names A B --work DIR
python -m backend.scripts.content_groups odd    --names A B --work DIR
python -m backend.scripts.content_groups report --names A B [--data-only C] --work DIR --judged J [--odd O]
python -m backend.scripts.content_groups time   --db DB --dataset NAME --work DIR [--sizes 20000 40000]
```

**The work folder holds file paths and caption words, so it never goes in the repo**: the run
uses the git-ignored `.claude/local/content-groups/`. A set's vectors are the stored ones;
`--vectors-npz` adds the ones `look_for.py rank` computed and cached (Warcraft has none
stored), which G1 showed match the stored kind to a cosine of 1.0000.

**`group` keeps two groupings per set**: the silhouette's pick of k and the count rule's.
`sheet` and `report` decide which one is judged over **all** the sets named, by the user's
rule of 2026-12-16: the silhouette's if its pick is 4 to 12 on every set, else the count
rule's on every set. Only that grouping is judged.

## The algorithm, fixed before the run

All of it is constants at the top of the script, set before any grouping was looked at:
- **Spherical k-means in numpy** (ruling 4): unit float32 vectors, a seeded k-means++ start
  weighted by 1 − cos, four starts with the best total cosine kept, at most 50 iterations.
  An empty group takes the point farthest from its own centre. A group still empty at the
  end (exact duplicate vectors can do it) is dropped, so k can come out smaller than asked.
  Above 20,000 vectors the centres come from a seeded sample of 20,000 and every image then
  goes to its nearest one (ruling 5). Groups are numbered largest first.
- **k**: every k from 2 to 12, scored by the cosine silhouette on a fixed seeded sample of
  up to 2,000; the best score wins, ties to the smaller k. The count rule is
  `clamp(round(sqrt(n / 20)), 2, 12)`.
- **Names** (ruling 7): each caption is split by the app's own rule
  (`similar_captions_service.is_tag_like` and `_terms_with_spelling`, with its stopwords). A
  term qualifies for a group when it is in at least 25% of the group's captioned images, in
  at least 3 of them, and at least 1.5 times as often as in the rest of the dataset. The top
  three by share difference, ties by the term, make the name. A group with under 5 captioned
  images, or no term that qualifies, is "Group N". The category is Tags when most of the
  group's captions are tag-style, else Captions.
- **The same vectors give the same groups**: two runs on `test2` wrote identical groupings.

## The bar and the sheet

The first sheet's pass mark was the amendment's (ruling 1): on **each** set, groups judged one kind hold at least 80%
of the grouped images, and pooled over both sets at least 2 of every 3 names are right or
partly right, a "Group N" counting as wrong.

**An Opus review before the run** found the first draft too kind, and every fix went in before
any grouping was made. The two that changed the judging are batch H's ruling 14:
- **"One kind" has a fixed meaning, printed on the sheet**: one short phrase naming a subject
  or a scene, narrower than the dataset as a whole, fits about 9 in 10 of the images shown.
  Without it, "frames of this anime" would make every group one kind, and a call counts
  for every image in the group.
- **Unclear is capped**: unclear groups leave the share's denominator, so a set with more than
  20% of its images in unclear groups gets no verdict. Otherwise one group called one kind
  and the rest unclear would pass.

The other fixes:
- **The sheet shows the middle of a group, not only its most alike part.** Each card shows
  the 12 images nearest the centre, 8 at even steps through the rest of the order, the 4
  farthest, and the whole group behind a fold.
- **The name cannot sway the group call.** The group's size, its name and the name call show
  only once the group call is made, and the group call then locks. Why the name was chosen
  (its terms' shares in the group and in the rest) shows only after the name call.
- **Judgements are tied to the grouping.** The sheet stamps a fingerprint (the rule, and each
  set's k and group members) into its saved state and export, and `report` refuses
  judgements made on any other grouping. A regrouped set, or another `--names` list, can
  then never score old calls against new groups.
- **The centre update is a one-hot matmul**, since `np.add.at` was about 25 times slower and
  would have distorted the timing.
- **The report adds coverage and the tag/prose split**, and `time` runs 40,000 vectors so the
  sampling path is timed.

## The runs (H1a, 2026-12-16)

Read-only from the rig's production database:

| Set | Images | Vectors | Captions | Silhouette pick | Judged k | Group sizes |
|---|---|---|---|---|---|---|
| `test2`, Anime-2000s' captioned frames | 804 | 804 stored | 799 prose, 5 tags | 8 | 6 | 193, 178, 151, 106, 99, 77 |
| Warcraft, captioned | 661 | 661 computed (G1's) | 561 tags, 100 prose | **2** | 6 | 148, 142, 118, 118, 89, 46 |
| Anime-2000s, all (data only) | 10,051 | 10,051 stored | 804 | **2** | 12 | 1,105 down to 562 |

**The silhouette picked 2 on Warcraft**, outside 4 to 12, so both judged sets use the count
rule's 6 groups. It picked 2 on the full Anime-2000s too. Its scores are low throughout
(0.08 to 0.28), as expected of CLIP vectors, which hold no tight clusters. Whether the app
keeps the silhouette at all is left open (§ What it leaves open).

**Timing** (numpy 2.5.4 on the development PC; the whole of `choose_groupings`, eleven
k-means runs and the silhouette):

| Vectors | Seconds | Of which the silhouette |
|---|---|---|
| 804 | 0.40 | 0.03 |
| 661 | 0.31 | 0.02 |
| 10,051 | 2.60 | 0.19 |
| 20,000, resampled | 6.14 | 0.20 |
| 40,000, resampled | 6.21 | 0.18 |

The design's estimate was 14 s for 20,000 (ruling 5); the one-hot centre update beats it.
40,000 costs no more than 20,000 because the fit is capped at a sample of 20,000. The
resampled sets are real vectors with a small jitter (a cosine of about 0.98 to their source).

## The first sheet, and why it does not decide

**The user judged it on 2026-12-16**: all 12 groups one kind, and of the 12 names 6 right and
6 partly right, none wrong. By the first bar that is a pass, 100% on both sets. **The user
doubted the question**: whether a group is one kind depends on what it was grouped by, and
that is not obvious without knowing it. CLIP groups on no single axis: subject, framing,
colour and setting all pull at once, so some phrase fits almost any group once its axis is
guessed, and a question nothing fails cannot tell good groups from bad. The names verdict
stands, since the names are what tells a user which axis a group is on. The group calls stay
in the report for the record.

## The odd-one-out test

The standard check for a grouping with no stated axis, decided by the user on 2026-12-16
before it was judged (batch H's ruling 15). `odd` writes `odd-test2-warcraft.html` and its
answer key `odd-key.json`, which the page never contains:
- **10 rounds per group, 120 in all.** A round shows six images: 5 of the group, drawn from
  the whole group and not reused until it runs out, and 1 intruder from another group of the
  same set, picked from the half of that group nearest its centre, so it clearly belongs
  elsewhere. Its place among the six is random, and rounds of both sets are shuffled
  together. The page names no set or group.
- **The judge clicks the one that does not belong**, guessing when unsure, since a guess is
  part of the measure. Guessing finds it 1 time in 6, about 17%.
- **A set passes when the intruder is found in at least 70% of its rounds**, about four times
  chance; a group under 50% is reported as weak either way. An unanswered round leaves the
  verdict open.
- **The verdict**: the odd-one-out test on both sets, and the names' pooled bar.
- **The answers are tied to the plan**: the page stamps the key's fingerprint (the groupings'
  and every round's images and answer) into its export, and `report --odd` refuses answers
  or a key made on anything else.

## The result

**Judged by the user on 2026-12-16**, 120 rounds (`backend/scripts/content_groups_report.md`
has the full tables):

| Set | Intruder found | 95% Wilson range | Bar 70% |
|---|---|---|---|
| `test2` | 36 of 60, 60% | 47% to 71% | **fail** |
| Warcraft | 45 of 60, 75% | 63% to 84% | pass |

Names, pooled: 6 right and 6 partly right, a pass. **The verdict is fail**, on `test2`.

- **The groups are real, not chance**: guessing finds 1 in 6, and both sets are far above it.
- **They are loose on one show's frames.** On `test2` the groups named "round, straight,
  face" and "young, blue, spiky" were found 9 of 10 times each, and "sky, rectangular, low"
  7; the three named after hands and men only 3 or 4 of 10, so CLIP splits those frames in
  ways that do not hold. Warcraft's groups, named by sex, race and render type, scored 7 to 9 of 10 but
  for the largest ("solo male, default character underwear, 3d game model render"), at 5.
- **More rounds would not change it**: `test2`'s range reaches 71% at most.
- **The app cannot flag a loose group by itself**: a group's mean cosine to its centre does
  not follow its score. `test2`'s loosest group (0.846) scored 7 of 10, and its three weak
  ones (0.865 to 0.881) sit among the others (0.846 to 0.898).
- **No threshold was set** for `content_dominant` or `content_thin`, since the verdict drops
  both findings. The size data is in the report should they return.

## The verdict

**By the user, 2026-12-16**, recorded as batch H's ruling 16: **a smaller batch H**. It keeps
what a person reads with their own eyes, where a loose group shows itself in its thumbnails:
the Health page's Content section (the groups, their names and thumbnails, Show in gallery)
and the gallery's Typical filter. It drops the parts that would state a loose group as a
fact: the two findings (ruling 10) and the chat's `breakdown` view `by="content"` and its
context line (ruling 11). Rejected: parking H for the final PR to `main`, measuring again on
another setup (fewer groups, or the DINO vectors), and building it in full.

## Other vectors (2026-12-17)

The user asked whether another model's vectors would group `test2` better, and chose to
measure DINOv2 and SigLIP on the same two sets, by the same test (batch H's ruling 21). No
app code changed.

**The run.** Each image of both sets was embedded anew, from its file, with the weights the
app loads: `facebook/dinov2-base`'s CLS token, as `backend/ml/dino_scorer.py` takes it, and
the pooled output of `google/siglip-so400m-patch14-384`'s vision tower, the one Aesthetic
V2.5 loads. Every vector was computed so all three models saw the same files; the stored
DINO vectors agreed with the computed ones on `test2` (cosine 0.9996 at least), while only
236 of Warcraft's had one, a few of them stale. The harness grouped them with its own
`choose_groupings` and `describe` (the count rule's 6 groups on each set) and built one
`odd` sheet of 240 rounds, both models' rounds shuffled together. The harness has no flag
for vectors that replace the stored ones (`assemble` lets a stored vector win), so two
scratch scripts outside the repo drove it; the work folder is the git-ignored
`.claude/local/content-groups-vectors/`.

**The result**, judged by the user, every round answered:

| Set | Model | Intruder found | 95% Wilson range | Bar 70% | Agreement with CLIP's groups (ARI) |
|---|---|---|---|---|---|
| `test2` | CLIP (H1) | 36 of 60, 60% | 47% to 71% | fail | — |
| `test2` | SigLIP | 36 of 60, 60% | 47% to 71% | fail | 0.74 |
| `test2` | DINOv2 | 23 of 60, 38% | 27% to 51% | fail | 0.14 |
| Warcraft | CLIP (H1) | 45 of 60, 75% | 63% to 84% | pass | — |
| Warcraft | SigLIP | 49 of 60, 82% | 70% to 89% | pass | 0.84 |
| Warcraft | DINOv2 | 47 of 60, 78% | 66% to 87% | pass | 0.49 |

- **SigLIP groups as CLIP does.** Its groups were mostly CLIP's, and so were the scores:
  on `test2` the same groups held ("sky, rectangular, low" 9 of 10, "young, blue, spiky"
  8) and the hands group failed again (2). Warcraft's 7 points are inside both ranges.
- **DINOv2 split `test2` by framing**, with names such as "extreme, close, face" and
  "rectangular, angle, above", and three of its six groups were weak (2 or 3 of 10). On
  Warcraft three groups scored 10 of 10, and the tauren group 3.
- **The judge had seen these images before**, in H1, which can only have helped the new
  models; no CLIP control was in the sheet, by the user's choice.
- **The user's reading**: most misses were not misjudged, since the intruder would often
  have fitted the group under another way of dividing the frames. Every image belongs to
  several groupings at once, and k-means picks one without saying which. The test stays the
  right one for the app, since a group is shown to a person who must see what holds it
  together.

## What it leaves open

- **How the app picks k: settled.** Only the count rule's groupings were judged; the
  silhouette picked 2 on Warcraft and on the full Anime-2000s, outside the sensible range,
  and its scores were low throughout (0.08 to 0.28). H2's plan kept the count rule alone
  (batch H's ruling 17), and the algorithm moved into the app
  ([content-groups.md](content-groups.md)), where the harness now imports it from.
- **Whether other vectors group one show's frames better: settled, no** (§ Other vectors).
  CLIP stays; SigLIP tied it and DINOv2 did worse.
- **Grouping along an axis the user picks** is the open idea, unmeasured: by tags or
  captions on one subject (characters, framing, setting); along a typed phrase, through
  CLIP's text side as look for uses it; or the WD14 tagger's tags on anime sets. Fewer
  groups is untried too.
