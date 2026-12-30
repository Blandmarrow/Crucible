# File Browser

A built-in three-panel file explorer for browsing local folders, previewing images and videos, organizing files and folders while keeping dataset records in sync, and importing folders straight into a dataset. For other ingest methods (uploading, import dialog, rescanning), see [Datasets](datasets.md).

Available from **Files** in the sidebar dock. Click **`? Guide`** in the top right for a quick summary.

## Layout

- **Left panel** — drive roots and a quick-access shortcut to the datasets folder. Inside the datasets folder you may see `.orphaned`, which holds folders Crucible found at startup with no matching dataset record so nothing is deleted automatically → [what to do with them](datasets.md#creating-and-managing-datasets).
- **Center panel** — breadcrumb navigation, file list sortable by **Name**, **Size**, or **Modified** (click a column header to toggle ascending/descending), a **Media only** toggle to hide non-image/non-video files, and a context menu (rename, delete, or import into a dataset). Videos display a film-strip icon and are counted in the status bar.
- **Right panel** — live preview plus file size and modified date. Images also show dimensions, format, and embedded generation metadata (A1111 / ComfyUI); videos show a scrubbable player.

## Video previews

- **Automatic pause during file actions** — starting a rename or opening the delete or import dialog replaces the video player with **Preview paused** until you finish. On Windows, open media handles block renaming or deleting files; releasing the player lets the operation succeed, and canceling restores the preview.
- **Unplayable formats** — if a video cannot play in the browser, a note under the filename explains why. When Crucible detects an unsupported codec or container, it confirms the file itself is fine (importing, posters, and frame extraction read the file directly). Otherwise it lists both possibilities: either the browser lacks a decoder, or the file could not be loaded (moved, renamed, or deleted).

## Renaming and deleting

You can create folders, rename files and folders, and delete items directly from the File Browser. Renaming or deleting an image or video that belongs to a dataset keeps dataset records in sync automatically: deleting removes its thumbnail or poster and updates the dataset's image and video counts. Deletions are refused while that dataset has an active job running.

Several dataset-managed paths are protected:

- **Cannot be renamed** — a dataset's own folder (rename it on the Datasets page instead), any parent folder above a dataset, a dataset's internal `images`, `videos`, `thumbnails`, `.versions`, or `.training_runs` folders, and any folder containing dataset-tracked media, thumbnails, or posters. Renaming a file is also refused if the target name already exists or collides with another image's thumbnail filename.
- **Moving files across datasets** — File Browser does not move files; use the gallery's **More → Move to Dataset** action to move images between datasets while preserving captions, provenance, and thumbnails. Dataset-tracked files must remain directly inside their dataset's `images` or `videos` folder → [how this affects rescan](datasets.md#getting-images-in).
- **Unregistered files and folders** — your own folders and files not tracked by any dataset can be renamed and deleted freely.

## Importing folders

Import any folder of images directly into an existing dataset from a folder's right-click context menu without leaving the File Browser. Check **Include videos** in the import dialog to bring video files in as well.

## Keyboard navigation

Focus the file list and use `↑`/`↓` (`Home`/`End`) to move through entries while previewing images and videos live, `Enter` to open a folder, `Backspace` to go up, `F2` to rename, `Delete` to delete, and `Shift+F10` for the context menu. Press `?` for all [Keyboard Shortcuts](keyboard-shortcuts.md).
