# Labels

Subfolders organize *what an image shows*. Labels mark *what an image is useful for* — and each image can carry as many labels as you need.

Subfolders form a single-parent tree where every image lives in one folder. If images suited for special-effects training are scattered across `cars`, `city`, and `night`, labels let you tag them all `fx` in place and filter or export on that label without duplicating files.

Labels never modify caption text or appear in exported `.txt` files. They are curation metadata only.

## Setting up the vocabulary

Manage labels in **Settings → Labels**. The vocabulary is **global**: a label means the same thing across every dataset and travels with images copied or moved between datasets. You can only apply labels defined here, which prevents typos and near-duplicate names.

On the **Labels** tab you can:

- **Add** a label — enter a name (up to 64 characters) and pick a color. Names are case-insensitively unique, so `Reject` and `reject` cannot both exist.
- **Rename** a label by clicking its name. Renaming updates the spelling everywhere, including on images and in existing snapshots.
- **Recolor** a label by clicking its swatch to open a 20-color palette plus a **Custom** color picker. This color appears as a small dot on gallery cards.
- **Bind a hotkey** — assign one key from `a`–`z` or `0`–`9` by clicking **Set key** and pressing the key. Crucible warns you if another label already uses that key. Press Backspace or Delete to clear a binding.
- **Reorder** labels with the up/down arrows to set the display order used throughout the app.
- **Delete** a label — the confirmation dialog shows how many images currently carry it. Deleting removes the label from all images, and older snapshots restore without it.

Toggle **Label hotkeys in the image detail view** at the bottom of the tab to enable or disable keyboard shortcuts (on by default).

## Applying labels

- **One image at a time** — on the **Image Detail** page, the **Labels** section sits below detections and above generation metadata and source/license details. Active labels show as removable chips. Click **Labels** to open a searchable checklist of the full vocabulary; checking or unchecking attaches or removes labels while keeping the menu open for multiple picks.
- **With the keyboard** — on the **Image Detail** page, press a label's hotkey to toggle it on or off (confirmed by a `+ fx` / `− fx` toast). Paired with **←** / **→**, this lets you triage images rapidly. Typing inside the caption box never triggers label hotkeys.
- **In bulk** — select images in the gallery (including **Select all** across every page of your current filter) and click **Labels** on the selection toolbar. The dialog shows two searchable checklists: *Add to all selected* and *Remove from all selected*. Checking a label in one list unchecks it in the other. Applying an existing label or removing a missing one makes no change, so bulk runs are safe to repeat.

## Finding labeled images

Gallery cards display a colored dot beside the filename for each label (hover to see label names). If you have no labels defined, no extra space is used on cards.

To filter the gallery by label, open the **Filters** panel and use the **Labels** list:

- **Per-dataset counts & search** — each label shows how many images in the current dataset carry it, with a search box above the list for larger vocabularies.
- **Active chips & pinning** — check one or more labels to filter the grid; an active filter chip stays visible even when the panel is closed. Pin **Labels** to the filter row to turn it into a quick **Label** dropdown.
- **Any / All matching** — checking two or more labels reveals an **Any / All** toggle at the bottom: *Any* matches images with at least one selected label, while *All* matches images carrying every selected label.
- **Unlabeled filter** — click **Unlabeled** to find images with no labels at all. It is mutually exclusive with checked labels. Press Esc to close the list.
- **Remembered per dataset** — label filters save alongside your other gallery filters. Clear them via the chip's **×**, **Clear all**, or **Reset sort and filters**. If a saved filter references a deleted label, Crucible drops it quietly instead of showing an empty grid.

## Exporting by label

The **Export** page's **Filters** panel offers the same label picker with the **Any / All** toggle and an **Unlabeled only** option.

A label filter works like **Limit to subfolders** rather than a quality exclusion: it narrows the export's target set directly, so the preview image count shrinks to matching images without adding rows to the exclusion breakdown. Exported `.txt` sidecars, `captions.jsonl`, and `CREDITS.md` contain only captions and provenance — never label names.

## Labels and the rest of the app

- **Copying, duplicating, and moving** — images copied or moved to another dataset, or included in a duplicated dataset, keep their labels automatically because the vocabulary is global. (Unlike detections, labels represent a curation judgment about the image, so they travel with it.)
- **Edited copies** — crops, upscales, LUT grades, and detection crops saved as a *new* image inherit the original's labels along with its source and license.
- **Versioning** — snapshots record each image's labels, and restoring a snapshot restores that exact label state (labels deleted from the global vocabulary since the snapshot are skipped). Version diffs list label changes by name → [details](versioning.md).
- **Captions** — labels and captions never affect each other.

## What labels are not

- **Not tags** — labels never modify caption text or exported `.txt` files.
- **Not hierarchical** — there are no parent or nested labels.
- **Not per-dataset** — one vocabulary is shared across the entire app.
- **Not automatic** — Crucible never assigns labels automatically.
- **Images only** — labels apply to images, not videos.
