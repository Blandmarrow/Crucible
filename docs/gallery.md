# Gallery

Browse, filter, select, and sort the images in a dataset. Inspecting and editing a single image is covered in [Image Detail](image-detail.md), creating datasets and importing files in [Datasets](datasets.md), and filing images into folders in [Subfolders](subfolders.md).

Available from: the **Gallery** item on any dataset page.

## Browsing images

### Filtering and pinning

- **Search and caption filter** — The filter row keeps the search box (matches current and original filenames and caption text, with **×** to clear), the sort dropdown, and the caption filter (All / Captioned only / Uncaptioned) always visible.
- **Filters panel** — Most other filters live under **Filters**, which shows an active count (*Filters · 2*). Active filters appear on the row as removable chips (**×** clears one; **Clear all** clears filter chips and attribute filters while keeping your search, sort, and caption filter).
- **Attributes filter** — When the dataset defines at least one [attribute axis](attributes.md), a separate **Attributes** button sits right beside **Filters** (hidden when no axes exist). Open it to filter by staleness (**Any**, **Stale only**, or **Fresh only**) and per-axis rules (**Untagged**, or selected values matched with **Any**, **All** on multi-choice axes, or **Exclude**). Active attribute clauses appear as removable chips on the filter row, and whenever any images have stale attributes an amber **Stale (N)** toggle chip appears beside them (staying visible at `Stale (0)` while active so you can toggle it off directly).
- **Available filters** — Inside **Filters**, narrow by quality flags, score ranges (stack multiple field + min/max chips combined with AND), detected object labels, **Source video** (tracks frames from one video even after moving or renaming them → [Frame extraction](video-extraction.md#while-it-runs-and-afterward)), **license** (any standard license, free-text values under **Used in this dataset** → [license list](licenses.md#the-license-vocabulary), or **Missing license only** → [provenance](provenance.md)), and **label** (counts per label, search box for large vocabularies, plus **Unlabeled** → [Labels](labels.md)).
- **Content groups** — Pinned to the filter row by default and styled with a dashed `CLIP est.` border to distinguish unsupervised CLIP estimates from structured attributes. Pick any automatic or custom CLIP content group (with live counts), narrow to **Most typical 25%** or **Least typical 25%**, or open **Edit groups…** without leaving the grid. Selecting a group adds **Most typical first** (default) and **Least typical first** to the sort menu ([details](content-groups.md)).
- **Pin frequent filters** — Click **Pin to row** inside the **Filters** panel to place a filter control directly on the filter row (click again when ✓ is shown to unpin). Pins are saved per dataset.
- **Saved state and Health links** — Search text, filter chips, attribute filters, dropdowns, pins, and your current page are remembered per dataset across sessions. **Reset sort and filters** (bottom of **Filters**) clears everything except pins. Arriving from a [Health](analyst.md) finding's or [Analyst Chat](analyst-chat.md)'s **Open in gallery** clears other filters and restores toolbar controls or displays exact filter chips; if you already had filters active, **Back to my filters** appears beside the chip (with a **×** dismiss button on the filter row, or inside the Set Scope Popover for fixed sets with no separate **×**, surviving reloads and back-to-back links) so you can return to your previous filters and page in one click.
- **Fixed image-set pill & popover** — Viewing a fixed image set (from an Analyst Chat [fixed image set](analyst-plan-and-run.md#live-filters-vs-fixed-image-sets) tool or the [Quota solver](attributes.md)) shows an inline emerald set pill on the filter row without shifting the grid vertically. Click the pill to open its **Set Scope Popover**: switch between **Keep** and **Runner-ups** (or **Keep** and **Extra copies** for near-duplicate sets) with live counts, click **Export this Set** to open [Export](export.md#filtering-images) pre-narrowed to the active part, **Save as Label** to create or add to a global label, **Back to my filters** (when prior filters exist), or **Exit Set** (or click **×** directly on the pill).
- **Organization legend** — Click **`? Guide`** in the header for a 5-primitive **How organization works** legend comparing Subfolders, Labels, Structured Attributes, Content Groups, and Image Sets.
- **Send filter to Analyst** — Whenever any filter is active, **Ask the analyst** appears on the filter row to attach your current gallery filter to the [Analyst Chat](analyst-chat.md#attaching-a-gallery-filter) beside the gallery.

### Selecting images

- **Checkboxes and ranges** — Click the checkbox in any thumbnail's top-left corner to select it. Shift-click a second **checkbox** to select the range between them (shift-clicking the card itself toggles only that image). Adjust checkbox size (14–32 px) in **Settings → Gallery → Selection checkbox size**.
- **Select all across pages** — **Select all** selects every image matching your current filters across all pages without leaving your page; open the **⌄** menu beside it for *This page only*. Selections are additive across pages and subfolders until you click **Deselect all** or clear the selection bar. Very large selections cap at 20,000 images with a notice rather than silently truncating.
- **Full-page prompt** — If you select every image on the current page manually or via *This page only*, a banner above the grid offers the rest: *All 50 on this page selected — **Select all 1,240 matching filters***.
- **Pagination** — The footer bar shows your position and total matches (*Page 3 of 25 · 1,240 images*).
- **Keyboard navigation** — Move across tiles with arrow keys (`Home`/`End`, `PageUp`/`PageDown`), toggle selection with `Space`, range-select with `Shift+Arrows`, select the current page with `Ctrl+A`, and press `Enter` to open [Image Detail](image-detail.md). Press `?` for all [Keyboard Shortcuts](keyboard-shortcuts.md).

### The selection bar

When one or more images are selected, the selection bar opens below the grid without covering any thumbnails. Actions apply to your entire selection, and destructive actions confirm the exact count.

- **Default actions** — Shows the selection count, **Caption**, **Check captions**, **Score**, **Edit**, **Labels**, **Attributes**, **Move to**, **Compare**, **Ask the analyst**, **Group examples**, **More**, and (always on the right) **Delete** and **×** (clear). **Attributes** opens a bulk editor to replace, add, remove, or clear values for one attribute axis across the selection (disabled when the dataset has no axes or when the selection spans multiple datasets; see [Dataset attributes](attributes.md)).
- **More menu** — Holds **Merge tags**, **Upscale**, **LUT**, **Detect**, **Crop**, **Remove WM**, **Re-extract**, **Thumbnails**, **Set source/license**, **Move to Dataset**, and **Copy to Dataset**. On narrow panes or in Split View, overflow actions move into **More** under *Didn't fit*; in very narrow panes **More** shrinks to **⋯** and **Delete** to its trash icon.
- **Customize the bar** — Open **More → Customize bar…** to check or uncheck actions and reorder them with ↑ and ↓. Changes save immediately across all datasets and browsers; **Reset to default** restores the original layout.
- **Files open in another app** — If a selected image is locked by an external viewer or editor, Crucible skips it rather than half-deleting it. The selection bar and **Bulk Edit** delete the rest and report how many were kept; Image Detail refuses the delete with the reason until you close the other app.

### Reading image cards

- **Top overlays** — Selection checkbox (top-left) and quality-flag cluster (top-right) for NSFW, AI artifacts, Negative phrasing, duplicate, blurry, watermark, near-uniform, **Gate-rejected**, and **Stale scores**.
- **Bottom overlays** — Amber **Stale** attribute pill (bottom-left) when any structured attribute on the image is stale, aesthetic score (bottom-right), and a thin **style match meter** along the bottom edge showing the image's style-similarity percentile within this dataset ([reading the score](style-similarity.md#reading-the-score)). Unscored images show no meter, and you can hide it in **Settings → Gallery**.
- **Card footer** — Filename, optional license badge (off by default in **Settings → Gallery**), generation-info button when metadata is present, dimensions, optional 1-line compact attribute tag summary above the caption (on by default when the dataset has attribute axes; toggleable in **Settings → Gallery** and hidden on 0-axis datasets), and caption. Click any card to open [Image Detail](image-detail.md), **`Alt+click`** (or right-click → **Open beside**) to open it in split view without disrupting `Shift+click` selection, or right-click for **Open**, **Open beside**, and **Select / Deselect**.

### Quick actions

- **Add images** — At the right of the filter row: **Upload files…**, **Import folder…**, **Rescan from disk**, and the upload target subfolder ([details](datasets.md#getting-images-in)). The button label updates while an upload or rescan runs.
- **Look for…** — In the toolbar: ask a vision model which images match a description (running on your selection or current filtered view) and open the matches as a gallery filter ([details](look-for.md)).
- **Subfolders** — Organize images into logical subfolders (files stay flat on disk) and move or copy images or entire subfolders across datasets ([Subfolders](subfolders.md)).

## Sorting

Sort by newest/oldest, name, aesthetic score, style similarity, **Colorfulness**, brightness, **Caption match ↑** (likeliest mismatch first after a [caption check](caption-check.md), unchecked images last), or **Custom order**. Crucible remembers your sort per dataset, and **Settings → Gallery** sets the default for new datasets.

Two sort modes are built for video frames:

- **Video timeline** — Frames ordered by when they appear in the source video, earliest first.
- **Shot order** — Frames grouped by cut shot, in shot order.

Both keep working even after you move or rename frames; non-video images sort to the end. Pair either with the **Source video** filter to inspect one video's frames on their own ([Frame extraction](video-extraction.md#while-it-runs-and-afterward)).

## Manual image ordering

Choose **Custom order** in the sort dropdown to activate drag-and-drop reordering:

- **Drag to reorder** — Drag any card to move it; the card dims in place while a floating preview follows your cursor. Order persists across sessions.
- **First activation** — Silently initializes custom order from your current page arrangement so existing sequences stay intact.
- **Renumber Files** — Visible in the toolbar while Custom order is active; renames all images in the current subfolder to `{slug}_001.ext`, `_002`, … in drag order so filenames match your training sequence.
- **Export order** — Exports always follow custom order (`sort_order ASC`, tiebroken by `created_at`), so numbered Kohya and AI Toolkit filenames match your drag sequence.
- **Analyst chat drag** — Dragging cards onto the Analyst chat pane beside the gallery attaches them to your message instead of reordering ([Showing the analyst images](analyst-chat.md#showing-the-analyst-images)).
- **Moves and new outputs** — Same-dataset subfolder moves preserve custom order. Cross-dataset moves and copies append after the existing sequence, and new files created by crop, upscale, or LUT sort last.
