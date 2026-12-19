# ComfyUI Queue

Manage a plan's queue on the **Rows** tab of the ComfyUI page: toolbar actions, LLM prompt generation, per-row folders, drag-and-drop, and the shared prompt library. For ComfyUI setup, workflow loading, pinned parameters, and running jobs, see [ComfyUI Generation](comfyui.md). For expanding a whole dataset from structured combinations, see [ComfyUI Blueprints](comfy-structured.md).

## Building the queue

The **Rows** toolbar holds the search and status filters (see [Folders](#folders)), **Reset failed** (shown when rows have failed; returns them to pending), the **Add** menu, and the **Library** toggle. Use **Add** to populate the queue:

- **Add row** — appends one empty row.
- **Paste prompts…** — adds one row per line of pasted text. Closing the dialog keeps your draft for next time.
- **Import .txt…** — adds one row per selected file, turning each file into a single prompt (internal line breaks collapse to spaces). Rows go into the selected folder, or the base folder when **All rows** is active.
- **Generate prompts…** — writes prompts with an LLM (see [Generating prompts with an LLM](#generating-prompts-with-an-llm)).
- **Edit prompts…** — runs find/replace, prepend, append, or remove across all prompts or only selected rows, with optional regex support.

Unavailable entries appear grayed out; hover over an entry to see why (most require a pinned parameter marked as **★ the prompt**).

Below the toolbar, the **selection bar** acts on checked rows. It stays in place even when nothing is checked so the table never shifts:

- **Set folder…** — assigns the same destination folder to every checked row.
- **Copy to plan…** — copies or moves checked rows into another plan in this dataset (see [Copying rows between plans](#copying-rows-between-plans)).
- **Save to library…** — saves their prompts to the shared prompt library.
- **Run selected** — runs only the checked rows regardless of status.
- **Delete** — removes checked rows after confirmation while keeping already-imported images. Disabled while the plan is running or while an automated run on it is running or paused.
- **Clear** — unchecks all rows.

For structured datasets, use the plan's **Blueprint** tab to define characters, places, and variations once and expand them into folder-organized rows → [details](comfy-structured.md). To run generation, scoring, captioning, and export automatically, see [Automated Runs](runs.md).

### Generating prompts with an LLM

**Add → Generate prompts…** writes prompts using any provider configured in **Settings → LLM Providers** → [details](llm-providers.md).

- **Instructions** describe *how* prompts should be written and are saved with the plan in Crucible so they match across browsers. **Request** describes *what* to generate for this batch.
- **Presets:** Click **+ Save as preset** under **Instructions** to reuse those instructions in other plans. Click any entry in **Presets** to fill **Instructions** (click `×` to delete it). These presets are separate from Captioning presets and store only the **Instructions** text.
- **Duplicate avoidance:** Crucible shares existing prompts with the model so new batches diverge from them, and drops exact duplicates automatically.
- **Generate N more** creates one batch in a review box where you can edit or delete lines before clicking **Add N rows**.
- **Generate until N** runs in the background, adding rows batch by batch **without a review step** until the queue holds N prompts. You can close the dialog, leave the page, or reload while it works; track or stop it from the dialog or the top progress bar. Rows already added are kept if you stop early. Skim the generated rows before running them.

## Folders

Each row's leftmost **Folder** column chooses where its images are filed, letting one run build an entire folder tree. Type a nested path like `salt-fen/iron-knight` directly, or check several rows and use **Set folder…**. Blank cells use the run's base folder. Missing folders are created when the run starts, and images are named after their folder instead of the plan.

The **Folders** list appears below the plan list with a row count for each folder. Click a folder to filter to its rows (and subfolders), or click **All rows** to show everything. The table groups rows under collapsible folder headers showing pending, failed, and done counts—plus a *from blueprint* tag when a blueprint created some rows. Click a header's arrow to collapse or expand it; Crucible remembers collapsed folders per plan.

Above the table, a filter box matches prompt text and folder names, and status buttons filter by pending, running, failed, or done. Finished rows display a thumbnail (with *+n* for multiple outputs); click it to open the image.

Rows hidden by a filter, a collapsed folder, **Set folder…**, or **Reset failed** are automatically unchecked, so batch actions never affect rows you cannot see.

A folder's **⋯** menu (or right-click) creates a **New folder inside…** or lets you **Rename…**, **Move to…**, or **Delete…** it. Empty folders stay in the list. Renaming or moving a folder updates its rows too. Deleting a folder removes its rows but keeps images already in the gallery. Folder actions are disabled while the plan is running.

**Blueprint rows** show a lock icon in their Folder cell because the blueprint tracks image counts per folder. Moving a blueprint row unlinks it from the blueprint: **Set folder…** prompts you to **Move and unlink** (the blueprint then counts its old folder as below target and refills it on the next **Top up**), **Move hand-made rows only**, or **Cancel**. Folders containing blueprint rows cannot be renamed, moved, or deleted from the folder list; rename them on the **Blueprint** tab instead.

## Editing rows

Click a row's `⋮⋮` handle to **Move to top of folder**, **Move up**, **Move down**, or **Move to bottom of folder**. Rows execute in table order. To move a row to a different folder, use **Set folder…**.

Click any cell to edit it in place. Editing a completed row's parameters resets it to pending for the next run, but **changing its folder does not**—folder edits only affect future generations, and completed rows keep their images. Click the `✎` icon in a parameter column header to set or clear that parameter across the entire queue at once.

## Dragging and dropping

You can also organize rows, folders, and prompts by dragging:

- Drag a row's `⋮⋮` handle onto a folder (in the sidebar or table header) to file it there, or between rows to reorder. Check multiple rows first to drag them together.
- Drop rows onto another plan in the plan list to copy them; hold **Shift** while dropping to move them instead.
- Drop rows onto a prompt library category to save their prompts there.
- Drag a library prompt onto the table to add it to the current folder, or onto a specific folder to add it there.
- Drag a folder onto another folder (or onto *(root)*) to move it with its rows. Drag a library category onto another category (or onto *Top level*) to move it.
- Drop `.txt` files from your computer onto the table to import one prompt per file, or drop a workflow `.json` onto **Workflow template** to load it.

A label beside the pointer explains what the drop will do. Moving blueprint rows prompts for confirmation first. Dropping rows onto their current folder or prompts onto their current category does nothing. Rows cannot be dragged while the plan is running, and blueprint folders cannot be dragged.

Files dropped elsewhere on the page are ignored instead of opening in your browser tab.

## Prompt library

The prompt library is shared across every dataset and plan so you can reuse prompts anywhere. Click **Library** in the toolbar to open it beside the queue, and click **Library** or `✕` to close it. Crucible remembers whether the panel was open.

- **Nested categories:** Enter a path such as `portraits/studio` to display a tree with prompt counts (including subcategories). Click a category's arrow to collapse or expand it.
- **Search:** Filter prompts by prompt text or category name using the box at the top.
- **Edit:** Click a prompt's `✎` icon to edit it. Duplicate text within the same category is rejected.
- **Check prompts** to act on them. Action buttons stay above the list—grayed out until at least one prompt is checked—so the list never jumps:
  - **Add to plan** adds checked prompts as new rows in the chosen folder (defaulting to the folder selected in the sidebar).
  - **Move to…** moves checked prompts into another category, merging duplicates instead of storing them twice.
  - **Delete** removes checked prompts from the library.
- **Category actions:** Open a category's **⋯** menu (or right-click) to rename, move, or delete it along with its prompts. Renaming a category to match an existing one merges them.

**Save to library…** saves checked rows' prompt *text* under an existing or new category path, skipping duplicates. Other row parameters come from whichever plan you add the prompts to later.

## Copying rows between plans

Two ways to copy or move rows while preserving each row's folder:

- Use **Copy to plan…** in the selection bar to copy or **Move** checked rows into another plan in this dataset.
- Open the library panel's **Other plans** tab to browse rows from any plan in any dataset, check the ones you want, and click **Copy here** or **Move here**.

Copied rows carry their prompt and any parameter that exists as a per-row column in the destination plan. Unmatched values are dropped, destination plan defaults apply, and copied rows start as pending even if the originals already ran.

Moving blueprint rows prompts for confirmation just like **Set folder…**: the blueprint counts the old folder as below target and refills it on the next **Top up**. Moves are blocked while the source plan or any of its rows is running. Adding rows to a plan with a running or paused automated run is also blocked through every route (Add row, copy, paste, import, or library drop) so new rows are not pulled into the active run; finish or cancel the run on the **Runs** page first.
