# Decision 21: amendments for the follow-up action batches

**Status: living.**

*Index: [decisions.md](../decisions.md). The record: [21-dataset-analyst.md](21-dataset-analyst.md). The review that set these batches: [21-dataset-analyst-followups.md](21-dataset-analyst-followups.md).*

These are decision 21's amendments for the follow-up batches about what the chat does: the action framework and labels (D), caption edits (E) and, later, "look for X" (G). Batch D's was moved word for word out of [21-dataset-analyst.md](21-dataset-analyst.md) on 2026-12-11 when that record outgrew its word budget. The rulings they build on, numbered 1 to 9 and cited as "ruling N of 2026-12-10", are in [21-dataset-analyst-followups.md](21-dataset-analyst-followups.md).

- **2026-12-11, by the user: batch D, the action framework and labels.** The design the
  user approved for rulings 2, 3, 5 and 7 of 2026-12-10, to be built in follow-up batch D
  in four PRs (the boxes are in `docs/dev/roadmap.md` under M12):
  1. **The snapshot setting is pinned at Confirm**, in the job's config, so a setting
     flipped while the job waits changes nothing, and the card says before Confirm
     whether a snapshot will be taken. `delete_duplicate_copies` snapshots whatever it
     says, as ruling 5 has it.
  2. **A line names a finding, a filter number or image numbers** (`filter:3`,
     `images:4,7,12`, at most 100 numbers), only numbers the chat gave out. Each action
     declares the scopes it takes: in D only the label and upscale actions take the new
     two, then E's caption edits. A filter or image scope pins exactly which images it
     covers, as the file actions do.
  3. **Two label actions**, `add_label "name"` and `remove_label "name"`, offered only
     while the chat's Tags category is on. Adding an unknown name creates the label,
     and the card says it is shared by all datasets. They **run at Confirm, with no job**:
     labelling takes milliseconds, and the queue's one worker would keep it behind any
     long caption or score job. The busy-dataset guard still holds.
  4. **A table records what an action changed**, for the label Undo of ruling 3 and E's
     caption Undo of ruling 8. An action that takes a snapshot keeps the snapshot as its
     undo.
  5. **Every pending card shows thumbnails** of its images, with "Show all".
  6. **The upscale action** takes `low_resolution`, the model as a card choice, Replace
     pre-selected with Copy offered (copies leave the finding standing), and shrinks the
     result so its short side lands at the dataset's target, not at the model's full
     scale.
  7. **An in-place upscale asks** when the setting is off: two buttons, "Snapshot, then
     upscale" and "Upscale without a snapshot", neither a default. With versioning off,
     only the second, with a warning that the originals cannot be recovered. With the
     setting on, it snapshots as any action does.
  8. **The `muse-glimmer-30b` yes/no bug is fixed without a reproduction**: the model is
     deleted, so the fix is built from the recorded reply and checked by unit tests only.

  Built with them (D1 to D4, PRs #238 to #240 and D4's): the upscale works only on images
  below the target, whatever the scope, and never ends smaller than it began, from the
  Opus review of PR #240. D4's trials ran the label and upscale conversations four times
  each on Qwen 4 and Gemma 4 12B, and a live check in the app confirmed, undid and
  upscaled for real; four prompt lines came from them: filter and image scopes only when
  tools are offered, "an action is not a tool", `count_images` named for a label's
  images, and earlier replies' numbers still holding. A fifth, telling the model not to ask first, was tried with the user's go and
  dropped, since it cost Qwen 4 seven passes (`docs/dev/analyst/trial-runs-m12.md` § Batch D,
  four runs each).

  Rejected: a forced snapshot before an in-place upscale, which the user turned down
  because it would fill the Versions page; filter and image scopes for the five earlier
  actions in D, since `move_to_rejects` and the duplicate delete depend on their finding;
  a per-image undo record for actions that snapshot, which would copy what versioning
  already does.
- **2026-12-11, by the user: batch E, caption edits.** The design the user approved for
  rulings 7 and 8 of 2026-12-10, ten recommendations and four choices with them, to be
  built in follow-up batch E in three PRs after a docs PR (the boxes are in
  `docs/dev/roadmap.md` under M12):
  1. **Four actions, one verb each**: `replace_text "old" "new"`, `add_trigger_word "w"`,
     `remove_trigger_word "w"` and `merge_tags "old" "new"`, as the label actions are two.
     D4's models handled the one-verb label actions well; one `edit_captions`
     action with modes would add a sub-format to get wrong.
  2. **A second quoted argument**, for `replace_text` and `merge_tags` only, under the same
     rules as the first: at most 64 characters, no quote inside. `replace_text`'s second may
     be `""`, which deletes the text (the user's choice).
  3. **Literal, whole-word and case-sensitive.** The model never sends a regex. Whole words
     because the Bulk Edit page's find and replace matches inside words, so "cat" to "dog"
     would turn "category" into "dogegory", which a model would not foresee. The Bulk Edit
     page gets a "Whole words only" box too (the user's choice).
  4. **`merge_tags` touches tag-style captions only**, by the health report's own test, and
     swaps whole tags, removing the duplicates that result. The card counts the prose
     captions it leaves alone.
  5. **A trigger word goes first.** A tag-style caption that has it further back has it
     moved to the front, not doubled; one where it is already first is skipped.
     **Uncaptioned images are skipped** (the user's choice): a caption of the trigger word
     alone would take them out of the `uncaptioned` finding, and `caption_uncaptioned`
     would then pass them by. Removing drops the word wherever it stands, as a whole tag
     or a whole word, and tidies the commas.
  6. **Scopes**: a finding, a filter or images, as for the labels, and a new **`all`** (the
     user's choice), since a trigger word is nearly always the whole dataset and a model
     without tools gets no filter number.
  7. **Privacy**: `replace_text` and the trigger words need Captions, since their match
     count could spell out caption text one guess at a time, as `search`'s does;
     `merge_tags` needs Tags.
  8. **They run at Confirm**, with no job and no snapshot, as the label actions do; the
     Bulk Edit page's own edit is synchronous too.
  9. **The card shows up to three captions before and after**, with the changed words
     marked. They are for the user and never reach the model.
  10. **Undo by hash, as ruling 8 has it**: an old caption goes back only where the
      caption's hash is still the one the action wrote; the rest are reported as edited
      since, or gone.

  Built with them (E1 to E3, PRs #244 and #245 and E3's): from the Opus reviews, an edit's
  changes are worked out once per request and narrowed in SQL, only the lines a match
  touched are tidied, files written before a failed commit are put back, and a trigger word
  further back in prose is moved rather than doubled. From E3's trials on Qwen 4 and Gemma 4
  12B, two prompt lines (a finding the user names is written as its id; the tag to keep may
  be new) and **`all` for the label actions too**, since a model asked to act on "every
  image" wrote it for one. This widens ruling 6, which gave `all` to the caption edits only;
  **the user confirmed it on 2026-12-12**, and kept every other action off `all`: scoring,
  captioning, the caption check, upscaling and the two file actions run jobs, take snapshots
  or delete files, and stay on their own findings.
- **2026-12-14, by the user: batch G, the measurement first.** The design the user
  approved on 2026-12-12 to 2026-12-14 for how G begins, rulings 4 and 7 of 2026-12-10.
  Before any app code, a measurement on real images shows how well a CLIP text search ranks
  the images that show a detail, and how well a vision model's yes/no answer finds them, as
  phase 5a measured before the caption check (`docs/dev/analyst/caption-agreement.md`).
  It is built in G1 after this docs PR, G0 (the boxes are in `docs/dev/roadmap.md` under M12):
  1. **The truth is the captions plus the user's review.** A caption that mentions the
     detail counts as a yes. The user then judges every image where a model and the
     captions disagree, and a random sample of images where both say no, to catch what the
     captions left out.
  2. **Two datasets, read-only**: `test2`, the 804 captioned frames of production's
     Anime-2000s, whose captions are **not hand-reviewed**, so the review carries more of
     the truth there; and Warcraft's 661 captioned images, hand-reviewed but for the 65
     undead ones. **Warcraft's labels are partial** (VFX on 81, Gore on 24), so a labelled
     image counts as a yes and an unlabelled one proves nothing. Anime-2000s has stored
     CLIP vectors; Warcraft has none, so the script computes them the app's way.
  3. **Two models**: Gemma 4 31B with thinking off on every image, and Qwen 4 35B-A3B with
     thinking on a seeded sample per detail (its caption or label hits, up to 50, plus
     random others up to 150), since a thinking model takes about ten times as long.
  4. **Details the captions rarely mention are in** (a watermark, text, a signature),
     since those are what G is for. The user judges every model yes on them, plus a
     random sample of its noes.
  5. **The user approves the detail list before anything runs**: about 12 phrases, each
     with its synonyms, picked from what the captions mention, plus 2 or 3 uncaptioned ones.
  6. **The pass mark, fixed before the run**: CLIP passes if, for at least 3 of every 4
     details, the top 20% of its ranking holds at least 90% of the true matches. A vision
     model passes if, pooled over the details, it catches at least 80% of the true matches
     and says yes to at most 5% of the images without the detail. Each model gets its own
     verdict, and both parts must hold on both datasets.
  7. **G's app design waits for the verdict**: the CLIP search, the job on the caption
     check's machinery and the label are planned after the user rules on the results.

  Changed on 2026-12-14 by the user, after Gemma 4 31B's run and before any judgement
  (record: `docs/dev/analyst/look-for-measurement.md`):
  8. **The review is capped at 100 judgements**, not every disagreement: Gemma's run left
     about 1,900 images to judge. A random sample per stratum is judged instead and scaled
     up. Gemma, asked about every image, defines the strata. Per dataset: **25** where it
     said yes and the caption is silent, **15** where it said no and the caption says yes,
     and **10** of its yeses on the uncaptioned details. Qwen is asked about the same 100,
     so both models are scored on the same judged truth.
  9. **What 100 cannot measure is stated, not estimated**: the pairs Gemma and the caption
     agree on are taken as right, so recall is an upper bound for matches the captions
     left out; the model numbers are pooled over the details, each rate with a 95% Wilson
     interval; and for the uncaptioned details only the precision of Gemma's yeses is
     measured, not recall.
  10. **The uncaptioned details are out of the pooled verdict**: their truth is a sample,
      so they are reported on their own. The pass mark is otherwise unchanged and applies
      to the point estimates, with the interval shown beside each.

  Changed on 2026-12-15 by the user, after the first report (record:
  `docs/dev/analyst/look-for-measurement.md` § Three rounds of review):
  11. **The review goes past 100 where a verdict rests on unseen pairs.** Qwen 4 failed the
      first report only because its yeses on pairs Gemma and the caption both called no
      counted as false unseen. The user judged every such lone answer instead: Qwen 4's lone
      yeses and its lone noes on agreed-yes pairs (169 pairs), then those of
      **Qwen3.8-Flash-Next, added as a third model** on the same sample with thinking off (42
      more): 311 judgements in all.
  12. **The verdict**: Gemma 4 31B with thinking off passes on both sets and is the model G
      is built against; Flash-Next is on the line, passing `test2` (a 4.7% false-yes rate,
      3.7 to 5.6%) and failing Warcraft (6.2%, 5.1 to 7.2%); Qwen 4 Q8 fails on false yeses
      on both (7.0% and 9.0%). The Qwen figures are the report's approximation over their
      sample, the ranges from the stratum rates' intervals only. CLIP fails on both, so in
      G2 **it orders the vision check's queue and never cuts it**, and the vision check runs
      on every image.
- **2026-12-15, by the user: batch G, the app.** The design the user approved after ruling
  12's verdict, to be built in G2a to G2d (the boxes are in `docs/dev/roadmap.md` under M12;
  the record is `docs/dev/analyst/look-for.md`):
  13. **A trial run first.** A run checks the first 25 images in CLIP order and shows its
      yeses; the user rewords, which makes a new run, or runs the rest. A weak phrase is the
      user's to fix: the app gives a quick way to see it, never a rewrite of it.
  14. **An optional "not this"**, at most 64 characters, added to the question as plain
      words. The measured wording is kept exactly when it is empty; the wording with it is
      unmeasured until G2d checks it on G1's glasses-glare images. Checked on 2026-12-15
      (`docs/dev/analyst/look-for-measurement.md` § The "not this" check): the model follows
      it literally, so it works when it names what the wrong yeses show.
  15. **A label is optional.** A run's answers are stored with the run, its matches open in
      the gallery as a filter, and "Add as label" is a button. A run left unlabelled is not
      wasted: its matches stay without a second run.
  16. **Two entry points, one service**: a "Look for…" dialog in the gallery, on the
      selection or else the current filters, and ruling 4's chat action, whose "not this" is
      a second quoted argument. A label from the chat is the `add_label` action on the run's
      filter number, so it keeps D's Undo; the gallery's button has none, as the labels
      modal has none.
  17. **The chat action takes a filter, images or `all`**, widening for this action alone the
      rule of 2026-12-12 that kept job actions on their findings: it changes no image and has
      no finding to stand on.
  18. **Images without a CLIP vector go last**, in a fixed order, and the dialog and the
      card say how many. The run never computes image vectors, which would keep CLIP beside
      the vision model on the same GPU; it loads CLIP only to encode the phrase, and unloads
      it again if it loaded it.
  19. **A run's answers are not mirrored on `VersionImageState`**: they record a run, as a
      job's result does, not something about the image, so a restore leaves them alone.
      They carry no staleness yet; the time of each answer is kept for when they do.
