# Subfolders

File a dataset's images into logical subfolders from the gallery's left sidebar: drag images into folders, expand or collapse the folder tree, and rename or re-nest subfolders. Subfolders are logical groupings — image files stay flat on disk. Browsing and filtering the grid is covered in [Gallery](gallery.md).

Available from: the subfolder sidebar on the left of any dataset's **Gallery**.

## Moving images into a subfolder

- **Drag onto a subfolder row** — Drag any image card onto a subfolder row in the left sidebar (works in any sort mode). Drop onto **(root)** to move an image out of its subfolder; **(root)** is always shown, even when empty. Dropping on **All** or empty sidebar space does nothing.
- **Drop feedback** — As you hover over a row, it highlights green, the dragged thumbnail fades so you can see the row underneath, and a green tag names the destination folder (plus the count when dragging a selection).
- **Single vs. selection drag** — Dragging a selected card moves the **entire selection**. Dragging an unselected card moves only that image and leaves your selection intact. Dropping onto the subfolder an image is already in makes no changes and shows an "Already in …" notice.
- **Automatic file renaming** — Whether moved files are renamed to match the target subfolder follows **Settings → Gallery → Subfolder rename on move** (the same setting used by the selection bar's **Move to** action). Use the selection bar's **Move to** action when moving images into a subfolder that does not exist yet.

## Expanding and collapsing the tree

- **Saved tree state** — Click the arrow beside a folder row to expand or collapse it. Crucible remembers which branches you left open per dataset across navigation and restarts.
- **Resetting filters** — **Reset sort and filters** clears your active filters and selected folder without collapsing the tree.
- **Auto-expanding on arrival** — Clicking a folder or following a link to one (such as from a video's extraction history) opens that folder and every parent branch above it so you can see both where you are and what sits inside.
- **Manual collapse sticks** — If you manually collapse the folder you are currently viewing, it stays collapsed even if you leave the page and return; parent branches above it reopen only as needed to keep your current folder visible. Following a direct link to a folder always opens it.

## Renaming and re-nesting a subfolder

Right-click any subfolder row to open its menu: create a subfolder inside it, **Rename…**, **Move to…**, move or copy it to another dataset, or delete it. The hover buttons on each row remain available alongside the menu.

- **Rename** — Turns the row into an inline text box. Press `Enter` to save, or `Esc` / click away to cancel. Slashes are ignored so renaming can never accidentally change nesting.
- **Move to…** — Lists every valid destination folder plus **(root) — top level** and previews the resulting path before committing. A folder cannot move into itself or its own subfolders, so those options are omitted.
- **Drag to re-nest** — Drag one subfolder row onto another to nest it, or onto **(root)** to move it to the top level. All images and nested subfolders move with it.
- **Filenames stay unchanged** — Renaming a subfolder does not rename the files inside it (for example, `characters_001.png` stays `characters_001.png` if `characters` becomes `people`). To match filenames to the new name, use **Renumber Files** under [Custom order](gallery.md#manual-image-ordering) or move images with **Subfolder rename on move** enabled in **Settings → Gallery**.

The **All** and **(root)** rows have no right-click menu: *All* is the unfiltered view, and *(root)* cannot be renamed (its move and copy buttons sit directly on the row).

## Folder naming rules

Leading and trailing spaces are trimmed automatically wherever you enter a folder name (sidebar, upload, import, move, or ComfyUI run folder). `knight ` and `knight` refer to the same folder, and `knight / a` matches `knight/a`. Spaces inside a name are preserved, so `dark knight` remains its own folder. When upgrading from an older version, folders that differed only by leading or trailing spaces are merged automatically (with a pre-merge backup saved in `backups/` beside your database).
