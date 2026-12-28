# Dataset Versioning

Snapshot-based version control for datasets — similar in concept to Git commits.

Available from: **Versions** in the dataset sidebar (click **`? Guide`** in the header for a quick overview).

## Three versioning modes

Configure versioning in **Settings**:

| Mode | Behavior |
|---|---|
| **Off** | Versioning is disabled; the **Versions** page is hidden, and creating snapshots, switching branches, or restoring is blocked |
| **Manual** | Every snapshot immediately copies all image files into the **version backup store** (a full point-in-time backup) |
| **Auto** | Snapshots record metadata only; image files are copied lazily on first overwrite or delete (**copy-on-write**), so disk usage grows only when you change an image |

In any mode, whenever Crucible overwrites or deletes an image that an existing snapshot still relies on, it backs up that file first so the snapshot stays restorable. Existing Auto-mode snapshots remain protected even if you later switch to **Manual** or **Off** — which means **Off** mode still uses disk space for older backups until you delete those snapshots and click **Prune storage**. Backups cover only files inside the datasets folder, so Crucible also refuses to edit any file that resolves outside it through a link → [details](datasets.md#getting-images-in).

> **Auto-mode caveat:** Copy-on-write only tracks changes made *through* Crucible. Edits made outside the app (such as in an external image editor or script) are invisible to it, so an Auto snapshot taken beforehand cannot restore the original pixels. Use **Manual** mode if you edit dataset files externally.

## What snapshots include

Snapshots capture **images and their metadata** — image files, captions, labels, gallery order, **provenance** (source name, URL, license, and attribution), quality scores (including brightness, saturation, and NSFW), and detections (boxes and masks on the **Image Detail** page).

- **Detections stay aligned with pixels** — if you crop an image and later restore a pre-crop snapshot, its boxes and masks return to their pre-crop positions and any post-snapshot detections are removed. Diffs summarize detection changes per image (for example, `3: face×2, hand`). Older snapshots created without detection data leave each image's current detections untouched on restore.
- **Provenance and scores revert together** — restoring a snapshot restores previous source, URL, license, attribution, and quality scores, and diffs list field-level changes per image. See [Source & License Provenance](provenance.md).
- **Videos are not captured** — a dataset's video clips and saved frame-extraction settings are untouched by snapshots or restores. Restoring a snapshot taken before frame extraction removes those frames while keeping the clip, so re-running extraction reproduces them cleanly.
- **Backup storage** — the **version backup store** lives at `{dataset_folder}/.versions/objects/` and deduplicates identical file content across snapshots so unchanged files are stored only once.

## Features

- **Snapshots** — create named, timestamped checkpoints with an optional description. Each snapshot carries a source badge: **Manual** (user-created), **Pre-restore** (created automatically before a restore), **Pre-reflag** (saved before re-flagging from stored scores on [Health](analyst.md)), **Branch init** (created when starting a new branch), **Analyst action** (saved before confirming a change in [Analyst chat](analyst-suggestions.md#suggested-actions)), or **Analyst plan** (taken before the first image-modifying Tier 1 edit in [Plan-and-Run Auto Mode](analyst-chat.md#plan-and-run-auto-mode)).
- **Pin** — pin a snapshot using its pin icon to keep it at the top of the list regardless of date.
- **Branches** — create named branches with independent snapshot histories. Switch branches or restore recent snapshots from the **sidebar accordion** without leaving your current page, or use the full selector on **Versions**. Delete any inactive branch (and its snapshots) via the trash icon; switch away from the active branch before deleting it.
- **Diff** — compare any two snapshots to see added, removed, and modified images with field-level changes.
- **Filter** — narrow the snapshot list using the search box (matches name or description) and the **After** and **Before** date pickers in the filter bar below the header.
- **Branch snapshot prompts** — in **Settings**, choose whether to prompt before checkout and branch creation (*Ask* mode) or take safety snapshots automatically (*Auto* mode).
- **Prune storage** — click **Prune storage** in the **Versions** header to permanently delete unreferenced files from the version backup store (such as after deleting old snapshots) and report how much disk space was freed.

### Restoring a snapshot

Rewinding a dataset's images to an earlier snapshot runs as a background job with a live progress bar, moving the **Current** indicator to the restored snapshot when done:

- **Pre-restore safety snapshot** — optionally snapshot the current state first (saved on your current branch). When enabled, the restore refuses to start unless every file can be backed up, stopping before changing anything and reporting how many files failed to back up.
- **Images added after the snapshot** — choose whether to keep or remove newer images. Kept images whose filename conflicts with a restored image are renamed aside (for example, `1.png` → `1_001.png`) so nothing is lost.
- **Moved images** — images moved to another dataset after the snapshot are restored here as fresh copies while leaving the moved originals untouched.

## Restore safety and limits

- **Dataset locking** — while a snapshot, restore, checkout, or prune job runs (or while an active Analyst plan holds the dataset), edits to that dataset (uploads, deletes, renames, caption edits, subfolder deletes, and renaming or deleting the dataset) and other versioning actions (creating snapshots, restoring, switching branches, pruning, pinning, deleting snapshots, and creating or deleting branches) are rejected with `"Dataset is busy"`. Retry once the job completes. Updating only the dataset's category or default license remains allowed.
- **Dataset renames** — renaming a dataset moves its folder and updates all snapshot records to match, so restoring a pre-rename snapshot puts images back in the dataset's current folder.
- **Partial restore warnings** — if some files cannot be restored (such as a missing backup, disk error, or file locked by another program), the restore still completes with a *"Restore complete with problems"* toast naming up to three files (with the full list in **Logs**). Affected images keep their previous pixels, scores, dimensions, and detections while receiving captions and other metadata from the snapshot. Branch switches report problems the same way and still complete the switch.
- **Folder boundary check** — before changing any files, a restore or branch switch verifies every target path. If any path falls outside the dataset's folder or belongs to another dataset, the operation stops immediately with `"Nothing was changed"` — leaving all files, captions, and snapshots untouched.
