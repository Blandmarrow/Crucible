# Content balance: the measurement

**Status: living.** M12 batch H's first step, H1: whether spherical k-means over the stored
CLIP vectors gives groups a person calls one kind of content, and whether names taken from
the captions fit them, measured before any app code, as G1 measured "look for X"
([look-for-measurement.md](look-for-measurement.md)). The user's rulings are decision 21's
batch H amendment
([../decisions/21-dataset-analyst-content-balance.md](../decisions/21-dataset-analyst-content-balance.md));
the family hub is [../analyst.md](../analyst.md). H1a (this harness, the groupings, the
timing and the sheet) is done; H1b (the judging and the verdict) is next.

## The harness

`backend/scripts/content_groups.py` is an offline harness in the manner of `look_for.py`,
and torch-free. It opens the database through a `mode=ro` URI and never writes it:

```text
python -m backend.scripts.content_groups group  --db DB --dataset NAME [--captioned-only] [--vectors-npz F] --name ALIAS --work DIR
python -m backend.scripts.content_groups sheet  --names A B --work DIR
python -m backend.scripts.content_groups report --names A B [--data-only C] --work DIR --judged J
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

The pass mark is the amendment's: on **each** set, groups judged one kind hold at least 80%
of the grouped images, and pooled over both sets at least 2 of every 3 names are right or
partly right, a "Group N" counting as wrong.

**An Opus review before the run** found the first draft too kind, and every fix went in before
any grouping was made. The two that change the judging are for the user to confirm before
judging:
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
keeps the silhouette at all is a question for H1b's verdict.

**Timing** (numpy 2.5.4, 32 CPUs, the whole of `choose_groupings`, eleven k-means runs and the
silhouette):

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

## What H1b does

The user judges `sheet-test2-warcraft.html` (12 groups) and exports `judgements.json` into the
work folder; `report --names test2 warcraft --data-only anime-full` then gives the pass mark,
the threshold data for `content_dominant` and `content_thin` (the largest group's share, and
the images in groups under 3%, 5% and 8%) and the timing table. Its numbers go to a
`content_groups_report.md` beside the script, as `look_for_report.md` sits beside
`look_for.py`, and the user's verdict to the amendment.
