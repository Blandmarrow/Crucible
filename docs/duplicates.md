# Duplicate Resolution

Review and clear near-duplicate groups found by a scoring run, one group at a time or across hundreds of groups at once.

Duplicate detection runs automatically during a scoring job (see [Quality Scoring](scoring.md)). Crucible computes each image's `perceptual hash (pHash)`—a compact visual fingerprint that stays similar across resizes and recompression—at import time, and checking **Technical · OpenCV** compares those hashes to group matches and set the **Duplicate** flag.

Available from: the **Score images** sidebar item on any dataset page, below the scoring controls. The gallery's duplicate badge and **Duplicate** filter also point to these images.

> **Tip:** To find near-duplicates that perceptual hashing misses—such as cropped, re-lit, or slightly shifted video frames—ask [Analyst Chat](analyst-chat.md) to search for near-duplicates over stored CLIP embeddings (see [What the Analyst Sees](analyst-context.md#tools)). That search is read-only and saves fixed sets you can inspect or label in the Gallery without changing quality flags.

> **Warning:** Resolving duplicates permanently **deletes files**. Check the confirmation dialogs carefully; there is no undo unless you created a [version snapshot](versioning.md).

## Resolving individual groups

After a scoring run finds duplicates, the **Duplicate groups** panel displays each group as a thumbnail row, oldest first. The image the scan chose to keep has a green outline and a **kept** label. Each group header shows the active hash distance threshold from **Settings → Quality Thresholds**.

Each group offers three actions:

- **Keep best:** Keeps the image with the highest aesthetic score and deletes the rest. Unscored images always rank last, never first. If no image in the group has an aesthetic score, **Keep best** is disabled—use **Keep first** instead. It is also disabled if the group mixes scores from two different aesthetic models (thumbnails display a model label under each score); re-score the group with one model to re-enable it. See [Choosing the aesthetic model](reading-scores.md#choosing-the-aesthetic-model).
- **Keep first:** Keeps the image labeled **kept** (always first in the row) and deletes the rest.
- **Compare:** Opens the group in [Compare](compare.md), side by side and best-first (when scored by one model), so you can zoom in together and click **Keep this one** under your preferred image.

Groups with more than 10 images collapse the rest behind a **+N more** button. The panel loads 25 groups at a time with a **Show 25 more** button at the bottom.

## Clearing many groups at once

Large datasets can produce hundreds of duplicate groups. Two bulk buttons at the top of the panel resolve every matching group in one action:

- **Keep best in N groups:** Applies **Keep best** to each rankable group. Groups with no aesthetic scores or mixed aesthetic models are skipped rather than resolved by another rule; the tooltip reports how many are skipped and why. The button disables itself only if every group would be skipped.
- **Keep first in N groups:** Applies **Keep first** to every matching group.

When at least one group consists entirely of frames from a single video, three filter buttons appear beside the bulk actions: **All**, **From one video**, and **Mixed or no video**. Use them to clear safe groups all at once and review video-frame groups manually. **Bulk buttons always act on every group matching the active filter**, including groups further down the list that have not been expanded yet.

Bulk actions always ask for confirmation. The dialog lists how many images will be deleted across how many groups, which rule picks the survivor, how many groups come from a single video, and how many groups are skipped (unscored or mixed models). Progress updates inside the button; if a run fails partway, groups already resolved stay resolved and Crucible reports how many finished. Any file currently open in another program is skipped rather than deleted, and the summary tells you how many were kept.

## Clearing a group outside this panel

Because a duplicate flag describes a relationship between matching images, Crucible updates it automatically whenever you remove copies elsewhere:

- **Deleting images** from the gallery, lightbox, bulk delete, or file browser clears the **Duplicate** badge from the last remaining image—it is no longer a duplicate of anything anymore. If two or more copies survive, they stay grouped even if you deleted the image originally marked **kept**.
- **Copying or moving images** to another dataset keeps duplicate flags only when their matched copy moves with them; an image copied on its own loses the flag. Duplicating an entire dataset keeps its internal groups intact.
- **Fixing stale counts:** If a dataset shows an unexplained duplicate count—from an older version of Crucible or after tightening the threshold—re-run scoring with **Technical · OpenCV** checked. The grouping pass refreshes all duplicate flags and clears outdated marks without touching blurry, watermark, or other quality flags.

## Duplicates from the same video

Perceptual hashes cannot tell a held animation cel or recycled footage apart from a redundant copy, so distinct frames extracted from one video often land in the same group. When every image in a group comes from the same video, Crucible displays a warning banner naming that video, and each thumbnail shows its timestamp and shot number. Groups from multiple sources label each frame with its own video name instead.

Both **Keep best** and **Keep first** still work on same-video groups, and both ask for confirmation first. Because both actions delete the same frames in one click, both show the same warning listing the video name, the timestamps to be deleted, and which image will be kept (**Keep best** keeps the highest-scoring frame; **Keep first** keeps the scan's first pick, which may not be the highest-scoring one). See [Frame extraction](video-extraction.md) for details on video frames.
