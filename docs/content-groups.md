# Content groups

Inspect what a dataset contains—either automatically or using your own custom groups—from each image's stored **CLIP embedding** (a visual fingerprint created by the CLIP model). No image is modified and no data leaves your machine.

Access content groups from the **Gallery** (the dashed `CLIP est.` **Content group** filter starts pinned to the filter row and can be unpinned under **Filters**, alongside **Group examples** on the selection bar) or from the **Content Groups** tab on **Health**. Both share the same **Auto / Custom** editor.

## Groups are a guide, not a verdict

CLIP groups images by many visual traits at once: subject, framing, color, and setting. Even with custom phrases and example images, borderline matches occur. Always **judge each group by its thumbnails**, never by its name or count alone. For this reason, content groups never trigger Health findings. In [Analyst Chat](analyst-chat.md), the analyst can inspect your Auto and Custom content groups (including saved or paused custom definitions), run fast read-only CLIP visual searches over stored embeddings, combine active content groups with other Gallery filters, and propose custom content-group updates behind a confirmation card with **Save & Regroup** / **Save only** and one-click **Undo**—always labeled as CLIP-estimated and respecting your chat privacy toggles (Custom group names, saved/paused match phrases, and exclude phrases require **Name and goal**, and Auto names require **Tags** or **Captions**).

## Before you start

Every image you want grouped needs a stored CLIP embedding from **Score images → Style embeddings · CLIP** (runs on your GPU). Images without an embedding are skipped and counted. If you run a local LLM or ComfyUI on the same GPU, enable **CLIP text queries on CPU** in Settings → [Analyst](llm-providers.md#analyst) (`0 VRAM, ~0.6 GB extra RAM peak while running, ~0.2 GB kept afterwards on open_clip 3+`; `~3–4 GB peak / ~1.5–2 GB kept` on `open_clip 2.x`) so custom-group phrase encoding never contends for VRAM.

- **Auto mode** requires at least **30** images with CLIP embeddings.
- **Custom mode** works with **1 or more** images that have CLIP embeddings.

## Auto mode

Auto mode clusters CLIP embeddings automatically by visual similarity (using spherical k-means) into 2 to 12 groups depending on dataset size, sorted largest first. Each group is named from up to three distinctive tags or caption words that occur far more often there than in the rest of the dataset (falling back to **Group N** when captions do not distinguish it).

## Custom mode

Switch to **Custom** in the **Content groups** window (open via **Edit groups…** on the Gallery filter row—labeled **Set up groups…** before the first run—or **Edit groups…** / **Custom groups…** on Health) to define **1 to 100** custom groups. Pick any group in the left-hand list to edit its settings on the right:

- **Group name**: Label shown in the Gallery filter and Health overview.
- **Pause or include**: Uncheck a group in the list to pause it when grouping—paused groups stay saved, are skipped during the run, and do not trigger CLIP text encoding. Use **Only selected** to run a single group quickly or **Enable all** to turn everything back on.
- **CLIP match phrases** (optional): Up to 20 short visual descriptions per group (one per line or comma-separated). Describe visible traits rather than domain or character names CLIP does not know. Multiple phrases are averaged together.
- **Exclude phrases** (optional): Up to 20 short visual phrases per group to push lookalikes away. Leave blank on your first run, then add only specific false matches you spot. Describe what unwanted images show without using "no" or "not" (for example, `character portrait, glasses` instead of `no glasses`), and avoid repeating words from your match phrases. Especially useful for a single group against **Other / Unmatched** or bleed-over between two groups.
- **Example images** (optional): Pick up to 50 images per group from this dataset using **Examples** inside the modal, or select images in the Gallery and click **Group examples** on the selection bar. Multiple examples are averaged together.
- **Blending and fallback**: When a group has both phrases and examples, Crucible aligns their score scales across the dataset and blends them 50/50 (preserving true group size differences). A group with neither falls back to matching its group name. Example-only groups require no GPU text encoding.
- **Matching mode**:
  - **Linked** (default): Each image goes to its single best group (or **Other / Unmatched**). Best when separating similar groups (such as characters or styles) and keeping uneven group sizes balanced.
  - **Independent**: Each group runs as a separate CLIP search, so images can match multiple groups and pausing or editing one group never affects another. Use this for overlapping traits (like `outdoor` and `close-up`) or one-off searches. **Off** is disabled in Independent mode because every group needs a match cutoff.
- **Other / Unmatched strictness (Match cutoff)**: Controls how easily weak or ambiguous images fall into the **Other / Unmatched** bucket pinned at the bottom—**Off** (every image joins its closest group; linked 2+ groups only), **Loose** (default for 2+ linked groups), **Balanced** (default for 1 group or Independent mode), or **Strict**. The threshold adapts automatically to the dataset's score distribution.
- **Deleting and clearing**: Use the trashcan button to remove any group, including the last one (saving an empty draft—or removing all custom groups via an Analyst Chat action—clears any active custom groups while leaving Auto groups intact). Click **Clear active groups** in the footer of either tab to remove the active grouping while keeping your saved custom drafts.
- **Saved per dataset**: Custom definitions survive switching back to **Auto** and regrouping later. Deleted or edited example images are flagged and skipped cleanly. **Group images** saves your definitions first, so nothing is lost if regrouping fails (for example, missing CLIP embeddings or an uninstalled CLIP model for match phrases); use **Save draft** to save definitions without regrouping.

## In the gallery

- The **Content group** filter starts pinned to the filter row (unpin anytime under **Filters → Pin to row**) with dashed `CLIP est.` styling to separate fast visual estimates from structured attributes. Choose any group with live counts, narrow to **All of the group**, **Most typical 25%** (strongest matches, or clearest unmatched images for **Other / Unmatched**), or **Least typical 25%** (borderline cases), and open **Edit groups…** without leaving the grid.
- **Ranked order by default**: Selecting a group adds **Most typical first** and **Least typical first** (**Clearest first** / **Borderline first** for **Other / Unmatched**) to the main **Sort** menu and activates **Most typical first** automatically. Switch to any regular sort whenever you like; clearing the group removes those options and restores your previous sort.
- Select images in the grid and click **Group examples** on the selection bar (visible by default; hide or move it under **More → Customize bar…**) to add them to an existing custom group or create a new one, then click **Save** or **Save & Regroup**.

## On the Health page

The **Content Groups** tab on **Health** (framed with a dashed `CLIP est.` border and a **Fast Unsupervised Estimate** badge) gives a dataset-wide balance overview inside a bounded scroll panel: search groups by name, sort by size or name, switch **Auto | Custom** inline, click **Recompute** or **Edit groups…**, inspect share bars, six-thumbnail strips, and coverage/changed-since counts, and click **Show in gallery**. Expand any row to compare its 12 most typical and 12 least typical thumbnails, inspect its caption terms (Auto) or match phrases, exclude phrases, and examples (Custom), and open either 25% slice in the Gallery.
