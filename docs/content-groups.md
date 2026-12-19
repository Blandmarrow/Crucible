# Content groups

See what a dataset is made of — either automatically or using your own custom groups —
from each image's stored CLIP vector. No image is changed and nothing is sent anywhere.

Available from: the **Gallery** (**Content group** pinned to the filter row by default —
and unpinnable in **Filters** — plus **Group examples** on the selection bar) and the
**Content** section at the bottom of the **Health** page. Both share one **Auto / Custom**
editor.

## Groups are a guide, not a verdict

CLIP sorts by many things at once: subject, framing, colour, setting. Even with custom
phrases and example images, some matches will be borderline. Always **judge each group by
its thumbnails**, never by its name or count alone. For the same reason, content groups are
never a Health finding, and the analyst chat does not see them.

## Before you start

Every image you want grouped needs a stored CLIP vector from the Quality page's
**Style embeddings · CLIP** check (runs on your GPU). Images without a vector are left out
and counted.

- **Auto mode** needs at least **30** images with a CLIP vector.
- **Custom mode** works from **1** image with a CLIP vector upwards.

## Auto mode

Auto mode clusters the dataset's CLIP vectors automatically (spherical k-means) into 2 to
12 groups based on dataset size, largest first, and names each group from up to three tags
or caption words that appear far more often there than in the rest of the dataset (or
**Group N** when captions do not distinguish it).

## Custom mode

Switch to **Custom** in the **Content groups** window (**Edit groups…** on the Gallery
filter row, which reads **Set up groups…** until the dataset is first grouped, or **Edit
groups…** / **Custom groups…** on Health) to define **1 to 20** groups of your own:

- **Group name**: the label shown in the Gallery filter and Health overview.
- **CLIP match phrases** (optional): one or more short visual descriptions (one per line or
  comma-separated), up to 20 a group. Describing what the images look like works much better
  than domain or character names CLIP does not know. Multiple phrases are averaged together.
- **Exclude phrases** (optional): up to 20 short visual phrases to gently push away from the
  group (leave blank on your first run, then add only the specific lookalikes you see
  sneaking in). Write what the wrong images look like without "no" or "not" (for example,
  `character portrait, glasses` rather than `no glasses`), and avoid repeating words from
  your match phrases. Most useful for a single group against **Other / Unmatched** or
  stubborn bleed-over between two groups.
- **Example images** (optional): pick images from the dataset with **Examples** (inside the
  modal) or select images in the Gallery and choose **Group examples** on the selection bar.
  Up to 50 a group, all from this dataset. Multiple examples are averaged together.
- **Blending & fallback**: when a group has both phrases and example images, Crucible blends
  them 50/50 after aligning their score scales across the dataset (preserving true group
  size imbalance). If a group has neither phrases nor examples, it falls back to matching
  its group name. Example-only groups need no GPU text encoding at all.
- **Other / Unmatched strictness**: controls how easily weak or ambiguous images go into the
  **Other / Unmatched** bucket pinned at the bottom — **Off** (every image goes into its
  closest group), **Loose** (default for 2+ groups), **Balanced** (default for 1 group,
  where **Off** is disabled), or **Strict**. The cutoff adapts automatically to each
  dataset's score distribution.
- **Saved per dataset**: your custom group definitions survive switching back to **Auto**
  and regrouping later. Deleted or edited example images are flagged and skipped cleanly.
  **Save & Regroup** saves your groups first, so if grouping then fails (no image has a CLIP
  vector yet, or match phrases need a CLIP that is not installed), the message says your
  groups were saved and nothing is lost.

## In the gallery

- The **Content group** filter starts pinned to the gallery filter row (unpin it any time
  under **Filters → Pin to row**). Pick any group (with live counts), narrow to **All of
  the group**, **Most typical 25%** (best matches, or clearest unmatched images for
  **Other / Unmatched**), or **Least typical 25%** (edge cases and borderline matches),
  and open **Edit groups…** without leaving the grid.
- **Ranked order by default**: while a group is selected, the main **Sort** dropdown gains
  **Most typical first** and **Least typical first** (**Clearest first** / **Borderline
  first** for **Other / Unmatched**), starting on **Most typical first** automatically so
  the strongest matches sit at the top. Pick any regular sort in the same dropdown whenever
  you prefer; clearing the group removes those two options and returns to your normal sort.
- Select images in the grid and click **Group examples** on the selection bar (shown by
  default; hide or move it in **More → Customize bar…**) to add them to an existing custom
  group (or create a new one), with **Save** or **Save & Regroup**.

## On the Health page

The **Content** section at the bottom of **Health** gives a quick dataset-level balance
overview: share bars, six-thumbnail strips, coverage and changed-since counts, **Edit
groups…**, one-click **Regroup**, and **Show in gallery**. Open any row to compare its 12
most typical and 12 least typical thumbnails, see its caption terms (Auto) or match phrases,
exclude phrases, and examples (Custom), and open either 25% quarter in the gallery.
