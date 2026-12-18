# Dataset Analyst: Health and Notes

The **Health** page lists what Crucible finds wrong with a dataset, by itself, with no AI
involved: images with no caption, images below your target resolution, duplicates, stale
scores, missing licences and more. Each finding says how many images it affects, shows them,
and points at the page that fixes it. In a column beside the findings you keep **notes**
about the dataset: your standing preferences, the decisions you made, and what is still to
do. Below the findings, a **Content** section groups the images by what they show, so you
can see what the dataset is made of: see [Content groups](content-groups.md).

The **Analyst** page is a chat about the dataset with an AI model you choose. The model reads
the findings, your goal and your notes, explains what matters most for what you are making,
and suggests what to do. It never changes the dataset itself: an action it suggests runs only
when you confirm it, after a snapshot unless you turned that off. See
[Analyst Chat](analyst-chat.md). The Health page and the notes work without it.

Open either from the sidebar, under a dataset (**Health**, **Analyst**), or pick it in a
split pane.

## The goal, target resolution and caption token limit

Three optional fields, set in the **New Dataset** and **Edit** dialogs on the Datasets page, or
on the Health page itself with **Edit** in its Goal box:

- **Goal**: what the dataset is for, in your own words, such as "SDXL style LoRA of
  watercolour landscapes". It is separate from the description, which usually says where the
  images came from. The [analyst chat](analyst-chat.md) reads it, under **Name and goal** in
  **What gets sent**, and the Health page reminds you when there is none.
- **Target resolution**: the short side, in pixels, the dataset trains at, from 64 to 16384.
  Leave it blank to use 1024. The "below the target resolution" finding checks against it.
- **Caption token limit**: how many caption tokens the model you are training reads, from 16
  to 4096. Leave it blank to use 77, CLIP's limit (SD 1.5, SDXL). Models with a T5 text
  encoder, such as Flux and SD3, read 256 or 512, so set it for those datasets. The "captions
  over the limit" finding, the caption editor's counter, the Stats token chart and the
  analyst chat all use it. The count is GPT-2's: close to CLIP's own, but only a guide for
  T5, which splits words differently.

## Reading the findings

Each finding has a level:

- **Error**: something that will break training.
- **Warning**: something that will probably hurt it.
- **Info**: worth knowing, often fine on purpose.

The tiles at the top of the page count the findings by level. Click **Errors**, **Warnings**
or **Info** to show only that level, and click it again (or **All findings**) to show them
all. **Resolved** counts the findings gone since the last snapshot (see below). The dataset's
card on the Datasets page shows the worst level as a badge (errors before warnings; info alone
shows no badge). The badge is from the last time the report was built, so it can be a little
behind; hover it to see when its counts last changed. **Check again** rebuilds the report, and
the line beside it says when it was last built.

The findings are grouped by level, worst first. Each shows its count ("12 of 340 images") and
up to three buttons:

- The **fix** button opens the page that deals with it, such as Captioning or Score Images.
- **Show images** opens the affected images, as on the Stats page. Click one for a larger
  view, its details, or to delete it.
- **Dismiss…** hides a finding you mean to keep (see below).

Click a finding's title to open it. It then shows the threshold or values behind it, and
**Open in gallery**, which shows the images in the gallery instead, where you can select them
and use the selection toolbar. The gallery clears its other filters and shows the finding as a
chip in the toolbar (or in the matching control, such as the caption filter); remove the chip
to see the rest. A finding that came back after a dismissal starts open, so you see why.

There is no single health score: one number hides the reason, and what counts as healthy
depends on what the dataset is for.

### What it checks

Videos are not checked; only images are.

| Finding | Level | When it shows |
|---|---|---|
| No goal set | Info | the dataset has no goal |
| Small dataset | Info | fewer than 20 images |
| Images with no caption | Warning | any image has an empty caption |
| Very short captions | Info | a caption of 1 to 4 tokens |
| Captions over the token limit | Warning | a caption reaches the dataset's caption token limit (77 when none is set: CLIP reads only the first 77 tokens and drops the rest). With no limit set, the card says how to raise it, and the analyst can suggest one |
| Captions that may not match their images | Warning | a caption check asked a vision model whether the caption describes the image, and it said no. Shows only after you have run a caption check |
| Captions not checked against their images | Info | a caption check has been run, but some captioned images were never checked or were edited since. Shows only after a caption check has been run |
| Below the target resolution | Warning | the short side is under your target (or 1024) |
| Rarely used aspect ratios | Info | 3 or more images sit in aspect-ratio buckets that each hold under 5% of the images |
| Blurry, watermarked, AI artifacts | Warning | the image's quality flag is set, and it is not in a `rejects` folder |
| Noisy, flat, NSFW | Info | the image's quality flag is set, and it is not in a `rejects` folder |
| Duplicate groups | Warning | a scoring run found near-identical images |
| No aesthetic score, no technical scores | Info | the image has not been scored |
| Scores older than the pixels | Warning | the image was edited in place after scoring ([details](reading-scores.md)) |
| Style outliers | Info | a style similarity run exists and an image scores far below the rest |
| No licence recorded | Info | neither the image nor the dataset sets a licence |
| A tag in nearly every caption | Info | one tag is in 90% or more of the tag-style captions |
| Tags used only once | Info | with 20 or more different tags, some appear in one caption only |
| Tag-style and prose captions mixed | Info | the smaller of the two kinds is 10% or more of the captions |

The quality flags use the thresholds in [Settings](settings.md), and each finding shows the
threshold now set. A flag is written when an image is scored, so after you change a threshold
the counts change only once you score again. Images filed in a `rejects` folder, at any depth,
are left out of these six: once they are filed away, the finding has done its job.

## Checking captions against images

A caption check asks a vision model, for each image, "does this image show: *the
caption*?". The model's leaning between yes and no is stored with the image. A "no" is a
caption worth a look, not proof of a mistake: in our tests the recommended model said "no" to
about one good caption in a hundred.

Run it from the Captioning page in **Check captions** mode (the switch at the top right):

1. **Pick a provider.** Only providers with **Send images** on are listed (see
   [Settings](llm-providers.md#llm-providers)). It is on by default for a server on this
   machine and off for one elsewhere, since the check sends every captioned image to it.
2. **Pick a model and click Check logprobs.** The check reads the model's token
   probabilities ("logprobs"), which not every server returns. One question about a small
   test image finds out. The answer is kept, so you check each model once. Models that
   passed are listed as buttons above the model box.
3. **Pick which images**, in the **Which images** section:
   - **Unchecked or changed**: the captions never checked, and the ones edited since.
   - **Selected**: the captions you selected in the gallery. As in the gallery's dialog,
     ones that already have a current answer are skipped unless you tick **Ask again**.
   - **Answered "no"**: only the captions whose current answer is "no", for example to ask
     again after fixing them.
   - **Re-check all**: every captioned image.

   The subfolder, minimum aesthetic score and flags to skip below them are the same ones
   Write mode uses. Images with no caption are never checked.
4. **Click Check captions.** The column on the right says how many captions it will ask
   about. While it runs, it shows the time left. When it is done, it shows how many said
   yes and no, and a button opens the "no" images in the gallery. A line below says how
   the last check on this dataset went.

**The recommended model is Gemma 4 31B with thinking off.** It is marked "measured" when
your server runs it that way. Other models that pass the logprobs check can run too, but
nobody has measured how often they are right. Gemma 4 12B, for one, raised many more false
alarms in our tests. A check makes one short call per image (two or three when an answer
is cut off). Like captioning, it does not count toward the analyst's token budgets; on a
paid provider each image is a paid call, and the panel says so.

An image's detail page shows its answer under the caption, for example "Caption check: no
(−2.31)". The number is how strongly the model leaned: below zero it leaned no. The answer
reads **stale** once you edit the caption or the pixels change, and stale captions are asked
again on the next check. The gallery's **Caption match ↑** sort puts the likeliest
mismatches first; a stale answer still sorts by how the model leaned on the old caption.

You can also check a few captions without leaving the gallery or the image:

- **From the gallery**, select images and click **Check captions** in the selection bar. The
  dialog uses the model you last picked (click **Change** to pick another) and says how many
  it will ask about. Captions that already have a current answer are skipped unless you tick
  **Ask again**. Images with no caption are never checked.
- **From an image's page**, click **Check this caption** (or **Check again**) beside the
  answer, for example after you edit the caption. Save the caption first: the check reads
  the saved one. If you have not picked a model yet, the button opens the Captioning page in
  Check mode so you can.

Once a dataset has been checked, the analyst chat can also suggest checking the captions
not checked yet, or edited since. See
[Suggested actions](analyst-suggestions.md#suggested-actions).

## Dismissing a finding

Some findings are fine on purpose: a trigger word is meant to be in every caption, and a
dataset of grainy film scans is meant to look noisy. Click **Dismiss…**, give a reason, and
the finding moves to the **Dismissed** list at the bottom. Click **Dismissed** to unfold it.

The reason is saved as a **preference** in the dataset's notes, so the analyst will know why.
A dismissed finding comes back on its own if its count more than doubles, unless you ticked
**Keep it dismissed even if it gets worse**. To undo a dismissal, click **Restore** in the
Dismissed list, or remove the note.

## Compared with the last snapshot

When you take a snapshot on the Versions page, Crucible records the findings at that moment.
The Health page then compares against the latest snapshot of the branch you are on: a finding
shows "was 12" when its count has changed, the Goal box says how many are resolved and how
many got worse, and findings that have gone since are listed as resolved under the findings. A snapshot taken before this feature has no findings recorded, so the page says
there is no baseline until you take a new one. See [Dataset Versioning](versioning.md).

## Notes

The **Notes** column on the right of the page holds two sets of notes, one per tab. On a
narrow pane it moves below the findings.

- **This dataset**: **Preferences** (standing rules, such as "Trigger word zxc comes first"),
  **Decisions** (what you decided and why, dated when you add it) and **Open items** (what is
  still to do).
- **About me**: shared by every dataset, such as "I train SDXL LoRAs with kohya".

The analyst chat can also suggest notes, which you accept one by one
([Suggested notes](analyst-suggestions.md#suggested-notes)). Type into a section's box and press Enter to add a note. Click a note to edit it, use the
arrows to reorder it, and × to remove it; the removal can be undone from the message that
appears. Notes are kept short so they fit beside the findings for a small AI model: 4,000
characters per dataset and 2,000 for About me by default, with a counter and bar above each
set. Once the dataset has a chat, the counter also says what share of that chat's model's
context the notes take ("≈ 2% of qwen's context"); the latest chat's model is the one used.
Change both limits under Settings → [Analyst](llm-providers.md#analyst), which also shows what
share of each provider's model's context full notes would take.

Notes belong to the dataset: deleting the dataset deletes them, and they are not part of a
snapshot or a duplicate. Duplicating a dataset does copy its goal, target resolution and caption token limit.

## The analyst chat

The chat, what it may send, the models it works with, its tools and budgets are described
in [Analyst Chat](analyst-chat.md), and the notes and actions it suggests in
[Analyst Suggestions](analyst-suggestions.md).
