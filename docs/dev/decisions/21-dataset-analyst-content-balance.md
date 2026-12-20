# Decision 21: amendment for batch H, content balance

**Status: living.**

*Index: [decisions.md](../decisions.md). The record: [21-dataset-analyst.md](21-dataset-analyst.md). The review that set the follow-up batches: [21-dataset-analyst-followups.md](21-dataset-analyst-followups.md).*

This is decision 21's amendment for follow-up batch H, the last of M12's follow-up batches: content balance, the step that ruling 6 of 2026-12-10 left for later ("grouping images by their stored embeddings"). It has its own file because [21-dataset-analyst-followups.md](21-dataset-analyst-followups.md), where batches A, B, C and F are, had no room left in its word budget. The rulings are numbered from 1 and cited as "batch H's ruling N".

- **2026-12-16, by the user: batch H, content balance.** The design the user approved, twelve
  recommendations and four choices with them, reviewed beside a mockup of the Health page's
  Content section and the gallery's Typical filter. Its PRs and H1's details are planned in
  a later session; nothing is built yet (the box is in `docs/dev/roadmap.md` under M12):
  1. **A measurement first, H1, with no app code**, as G1 was. A script groups `test2` (the
     804 frames, CLIP vectors stored) and Warcraft (661 images, vectors computed the app's
     way) and makes a contact sheet per group: 12 images near its centre, 4 from its edge,
     and the name the app would give it. The user judges each group as one kind of content
     or mixed, and each name as right, partly right or wrong. **The pass mark, fixed before
     the run**: groups judged one kind hold at least 80% of the images on both sets, and at
     least 2 of every 3 names are right or partly right. H1 also sets the two findings'
     thresholds (ruling 10), checks that the silhouette picks a sensible number of groups on
     real images (if not, the number comes from the image count), and times a grouping of
     20,000 images.
  2. **The CLIP vectors, not DINO's.** `clip_embedding` (CLIP ViT-L/14) describes what an
     image shows, and look_for already reads it; the DINO vectors were tuned to match style,
     which is M7's question.
  3. **Images without a vector are left out and counted**, never embedded by the grouping,
     which would need the GPU and a job. The section links the Quality page's CLIP
     embeddings check, which adds them. A grouping needs at least 30 vectors, and its
     findings fire only when at least 80% of the dataset's images have one, so a grouping of
     a part never passes for the whole.
  4. **Spherical k-means in numpy alone**, since CI installs neither scipy nor scikit-learn:
     cosine on normalised vectors, the number of groups from 2 to 12 picked by the silhouette
     on a fixed sample of 2,000, and seeded, so the same vectors always give the same
     groups. One level, with no sub-groups, since small models handle a flat list better.
  5. **Computed in the request on the CPU pool, not the job queue**, whose one worker would
     keep it behind a long caption job, as D3 found for the label actions. Timed with
     synthetic vectors on the development PC: 0.3 s for 800 images, 2.3 s for 5,000, 14 s
     for 20,000. Above 20,000 vectors the centres come from a sample of 20,000, and every
     image is then put in its nearest group.
  6. **One stored grouping per dataset** (the user's choice): a runs table and a members
     table (the image, its group, its cosine to the group's centre), with no foreign key to
     the image and not mirrored on `VersionImageState`, by batch G's ruling 19: it records
     what a run found, not something about the image. It pins its images, and the section
     counts what changed since (images added, removed, or with a vector cleared by a pixel
     edit). **Regroup replaces it**, so in an older chat a filter number on a replaced group
     resolves to nothing, and its chip says the grouping was replaced. Rejected: keeping past
     groupings, as look_for keeps its runs.
  7. **Names come from the captions, never from a model**: the three tags, or prose words, a
     group has far more often than the rest of the dataset. A group without captions is
     "Group N", shown by its thumbnails. Free, the same every time, and no image leaves the
     machine. A name made of tags is under the chat's Tags category, one of prose words under
     Captions.
  8. **A Content section on the Health page** (the user's choice). One row per group, largest
     first: its share bar, its name, 6 thumbnails near the centre and Show in gallery. Opened,
     a row shows a Most typical / Least typical switch over 12 thumbnails and why it has its
     name. Above the rows: the coverage, the grouping's age and what changed since, and Group
     or Regroup. A group opens in the gallery through a filter built as look_for's
     (`ImageFilterParams`, `FilterSpec`, the deep link, a chip), which `ToolFilter` refuses,
     so a model names a group only by the filter number the chat gave it. Rejected for now:
     a Stats page panel, and a page of its own.
  9. **A Typical filter in the gallery** (the user's choice, in place of a "most typical
     first" sort): within a group, all of it, the 25% nearest its centre (where repeats pile
     up) or the 25% farthest (the odd ones out). **No action picks images to remove** (the
     user's choice): a crowded group is thinned by hand, from that filter.
  10. **Two findings, both info, absent until a grouping exists**, as `style_outliers` is:
      `content_dominant` when the largest group holds more than about 40% of the grouped
      images, and `content_thin` when at least 3 images sit in groups that each hold under
      about 5%, after `aspect_ratio_spread`. H1 sets both figures. Info, not warn, since
      whether either is bad depends on the dataset's goal. Each has a filter that selects
      exactly its count, and the health cache key gains the grouping.
  11. **The chat gets an eighth `breakdown` view, `by="content"`**, not a new tool (batch B's
      ruling 5): each group's count and share as a filter number, its name behind its
      category, and one line in the context naming the groups, the largest share, the
      grouping's age and its coverage. **No new actions**: a group's filter number already
      serves `add_label`, `look_for`, `view_images` and the caption edits. Tools stay
      read-only, so a model cannot start a grouping; with none, the view tells the user to
      group on the Health page.
  12. **If CLIP fails H1, the results come back to the user** before anything is built (the
      user's choice). Rejected: trying the DINO vectors in the same measurement unasked, and
      dropping H for the final PR to `main`.

  The order proposed with the design, to be confirmed with the PR plan: H0, this amendment's
  roadmap boxes; H1a and H1b, the measurement and the user's verdict; H2a, the backend (the
  tables, the grouping and its names, the route, the filters, the findings); H2b, the Health
  section, the gallery chip and the Typical filter, the user docs and an e2e journey, which
  needs seeded vectors since e2e has no torch; H2c, the chat's view, the context line and the
  prompt lines; H2d, trials on Qwen 4 and Gemma 4 12B, a live check and the doc audit.

- **2026-12-16, by the user: H1's plan, and the odd-one-out test.** Planning H1 and judging
  its first sheet. Rulings 13 and 14 were made before the groupings ran, and ruling 15 before
  the odd-one-out sheet was judged. The record is
  [../analyst/content-measurement.md](../analyst/content-measurement.md).
  13. **H1's choices**: the name shows only after the group call; the silhouette's pick is kept
      when it is 4 to 12 on every judged set, else every set takes
      `clamp(round(sqrt(n / 20)), 2, 12)` groups; the full Anime-2000s (10,051 vectors) is
      grouped for timing and size data only; H0 rides in H1a's PR. The silhouette picked 2 on
      Warcraft, so both sets were judged at 6 groups.
  14. **Two rules from the Opus review before the run, for the first sheet**: "one kind" means
      one short phrase naming a subject or a scene, narrower than the dataset, fits about 9 in
      10 of the images shown; and a set with more than 20% of its images in unclear groups has
      no verdict.
  15. **The odd-one-out test decides the groups, at 70% per set.** The first sheet passed every
      group, and the user doubted the question: CLIP groups on no single axis, so some phrase
      fits any group once its axis is guessed, and a question nothing fails measures nothing.
      Each group now gets 10 rounds of 5 of its images, drawn from the whole group, and 1 from
      another group of the same set, typical of that group; the user clicks the one that does
      not belong. Guessing finds it 1 time in 6. **A set passes when the intruder is found in
      at least 70% of its rounds**; a group under 50% is reported as weak either way. The
      verdict is then that test on both sets plus the names' pooled bar from ruling 1, whose
      judgements stand; the group calls stay in the report for the record and no longer
      decide. Rejected: accepting the first sheet's pass with the doubt noted, and judging the
      same sheet again with a question about usefulness.

- **2026-12-16, by the user: H1's verdict.** After judging the odd-one-out sheet.
  16. **CLIP failed H1, and batch H is built smaller.** The odd-one-out test found the
      intruder in 36 of 60 rounds on `test2` (60%, a 95% range of 47% to 71%) and 45 of 60 on
      Warcraft (75%); the names passed, 12 of 12 right or partly right. By ruling 12 the
      result came back to the user, who chose to keep what a person reads with their own eyes,
      where a loose group shows itself: the Health page's Content section (ruling 8) and the
      gallery's Typical filter (ruling 9). **Rulings 10 and 11 are withdrawn**: no
      `content_dominant` or `content_thin` finding, and no `breakdown` view `by="content"` or
      context line, since both would state a loose group as a fact. Rejected: parking H and
      taking the final PR to `main` without it (which ruling 12 had rejected in advance),
      measuring again on fewer groups or the DINO vectors, and building H in full.

- **2026-12-16, by the user: H2's plan.** Planning the smaller H, beside the mockup drawn
  before the verdict, whose findings, 40% line and chat button rulings 16 and 18 to 19 drop.
  The record is [../analyst/content-groups.md](../analyst/content-groups.md).
  17. **k is the count rule alone**, `clamp(round(sqrt(n / 20)), 2, 12)`, the rule H1 judged.
      Rejected: the silhouette with the count rule as a fallback (it picked 2 on two of H1's
      three real sets), and a control to regroup with another k (unmeasured).
  18. **No "Ask the analyst about this group" button.** The chat learns nothing of content
      groups, as ruling 16 says; selecting images in the gallery and asking there still
      sends them as images. Rejected: the button, sending the row's 12 thumbnails.
  19. **A group's bar shows its share only**: the bar, the percent and the count, with no 40%
      line and no "over 40%" or "under 5%" badges, which were the withdrawn findings'
      placeholder thresholds. Rejected: keeping them as neutral marks.
  20. **Three PRs**: H2a, the backend (the algorithm moved into the app, the tables, the
      routes, the filter keys); H2b, the Health page's Content section, the gallery chip and
      its Typical select, the user docs and an e2e journey; H2c, a live check on a throwaway
      instance and M12's doc audit. Rejected: two PRs, the live check and audit folded into
      H2b.

- **2026-12-17, by the user: other vectors.** After asking whether a model like CLIP could
  group more accurately. The record is
  [../analyst/content-measurement.md § Other vectors](../analyst/content-measurement.md#other-vectors-2026-12-17).
  21. **DINOv2 and SigLIP were measured by H1's odd-one-out test, and CLIP stays.** One
      blind sheet of 240 rounds over both sets, judged by the user: SigLIP found the
      intruder in 60% on `test2` and 82% on Warcraft, DINOv2 in 38% and 78%, against CLIP's
      60% and 75%. Neither is worth a new embedding pass and column. The user's reading is
      that the data, not the model, sets the limit: a frame of one show fits several
      groupings at once, and a miss was often an intruder that fits under another of them.
      Grouping along an axis the user picks stays an open idea, unmeasured. Rejected: a CLIP
      control in the same sheet (360 rounds), so the user's earlier sight of these images
      may have helped the new models a little.

- **2026-12-20, by the user: superseded in part by [decision 23](23-analyst-content-groups.md).**
  The chat-exclusion clauses of rulings 16 and 18 are superseded: both Auto and Custom content
  groups are now readable in the analyst chat via `breakdown(by="content")`, a `numbers`-only
  context cue, and user-attached gallery filters, framed as CLIP-estimated (not ground truth)
  with coverage and staleness. Ruling 16's withdrawal of `content_dominant` and `content_thin`
  Health findings stays in force.
