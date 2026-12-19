# Datasets

Create datasets, organize them into categories, and bring images in by uploading, importing a folder, rescanning from disk, or importing captions. Once your images are in, browse and filter them in [Gallery](gallery.md) and organize them into subfolders in [Subfolders](subfolders.md).

Available from: the **Datasets** sidebar item. Upload, Import folder, and Rescan are also in the gallery's **Add images** menu.

## Creating and managing datasets

### Getting started

When you first open **Datasets**, a **Getting started** checklist guides you through the core workflow:

1. **1. Add images** — Import a local folder (with optional `.txt` captions) or create an empty dataset. Checks off automatically once any dataset holds images.
2. **2. Score quality** — Jump to **Score images** to measure sharpness, aesthetics, watermarks, and duplicates. Checks off automatically when you start a scoring job, or click its circle to toggle it manually.
3. **3. Write captions** — Open **Captioning** to generate or edit captions. Checks off automatically once any dataset has captioned images.
4. **4. Export for training** — Open **Export** to package filtered images and captions. Checks off automatically when you start an export, or toggle it manually.

Click **Dismiss** to hide the checklist. You can bring it back anytime from the **`? Guide`** button in the Datasets header by clicking **Show getting started checklist**. Every main feature page has a **`? Guide`** popover for quick in-app help ([details](workspace.md#in-app-help-and-guides)).

### Creating and editing

- **Multiple named datasets** — Each dataset points to its own folder of images.
- **Edit a dataset** — Rename it (Crucible moves its folder on disk and updates all image paths automatically), update its description, assign a **category**, or set default **source and license** fields (source name, URL, license, and attribution) that every image inherits ([details](provenance.md)).
- **Training targets** — In the New Dataset and Edit dialogs, set an optional **goal** (what the dataset is for), **target resolution** (the short side it trains at), and **caption token limit** (how many text tokens your trainer reads; blank defaults to CLIP's 77, while T5 models such as Flux read 512). The Health page, caption editor, and Stats page check against these targets ([details](analyst.md)).
- **At-a-glance badges** — Each dataset card and compact row shows a **health badge** with its worst finding level once its [Health](analyst.md) report exists, along with its default **source name** and a color-coded default license badge so you can spot commercial usability — or *No license* — right away.

### Sorting, view density, and categories

- **Sort** — Order datasets by Newest, Oldest, Recently updated, Name A→Z, Name Z→A, Most images, Fewest images, Largest, Smallest, or Most captioned %.
- **Density toggle** — Switch between the card grid and compact rows (about a tenth of the height per dataset) next to the sort control. Crucible remembers your choice.
- **Category groups** — Assign datasets to named categories to switch from a flat grid to collapsible folder sections, with "(Uncategorized)" first so new datasets stay near the top. Hover over a section header to rename or delete the category (which updates all datasets in it). Use **Collapse all** / **Expand all** in the toolbar; collapse state is remembered across sessions.
- **New category** — Create an empty named category saved in the app so every browser sees it — handy for planning a layout before assigning datasets. Empty categories stay hidden while the search box is active.
- **Category sidebar** — Once you have two or more categories, a sidebar lists them with counts. Click a category to show only its datasets, or drag-and-drop a dataset onto a sidebar category (or section header) to reassign it; drop onto "(Uncategorized)" to clear its category. While searching, the sidebar dims and all matches appear so nothing hides behind an unselected category.

### Duplicating a dataset

Duplicate a dataset to deep-copy its images, captions, subfolders, and metadata into a new dataset as a background job. You can duplicate from the current on-disk state or from a specific version snapshot.

- **Videos** — If the dataset holds videos, a **Copy N videos (size)** checkbox appears (unchecked by default so cloning never silently doubles gigabytes of footage). Check it to give the clone its own copies of each video, poster, and saved crop/trim settings, keeping extracted-frame links intact ([Videos](video.md)). This checkbox is disabled when duplicating from a snapshot because snapshots do not store videos.
- **Disk space** — Crucible checks that your drive has enough free space before starting.

### Dataset folder safety (`.orphaned`)

**The datasets folder belongs to one Crucible install.** At every startup, Crucible moves any unrecognized folder inside it into `.orphaned`, renamed `<name>-<date>-<time>`, and logs the move. Nothing inside `.orphaned` is deleted: this protects files from a lost database record, datasets created after a restored backup, or an incomplete delete. Completely empty folders are removed, and folders starting with a dot are left alone.

To recover a dataset from `.orphaned`:

- **If its database record is back** (for example, after putting a newer database back), stop Crucible and rename the folder back to its original name without the timestamp. Everything returns as it was.
- **Otherwise**, create a new dataset and **import** the moved folder's `images` directory with **Import captions** enabled, plus its `videos` directory with **Include videos** checked. Images and captions return, though database-only data (scores, labels, subfolders, detections, license edits, and version history) does not. For large datasets, move the files into the new dataset's `images` folder and run **Rescan** instead of copying them.

Once you are sure you do not need a folder in `.orphaned`, delete it in the [File Browser](file-browser.md) or your OS file manager. Never point two Crucible installs at the same datasets folder, and keep personal folders out of it — to use a dataset in another install, **import a copy** of its `images` folder. If the datasets folder looks unreachable or mismatched at startup (such as a disconnected network drive or a database copied from another machine), Crucible moves nothing and logs a warning.

## Getting images in

### Uploading and importing

- **Upload files** — Use **Add images → Upload files…** in the gallery to pick files. When a dataset has subfolders, the **Upload into** picker chooses which subfolder new uploads land in — the current subfolder, or *(root)* when viewing all images. It affects uploads only and does not change the grid filter.
- **Drag and drop** — Drop image or video files onto the gallery or onto any dataset card on the **Datasets** page (which shows a *Drop to upload* overlay). A live progress bar tracks processed files and stays visible in the top bar if you navigate away. Files that fail to upload count as **failed** and turn the bar amber; unsupported file types count separately as **skipped**. Either way, a toast names the file and explains why.
- **Import a folder** — Open the import dialog from a dataset card, the Datasets page header, or the gallery's **Add images** menu. Pick the target dataset, choose the source folder via **"Browse…"** or a typed path, and leave **Import captions** on to pull in matching `.txt` sidecars.
  - Turn on **Preserve source folder structure** to walk subdirectories and mirror their relative paths as logical subfolders; leave it off to place all images in one target subfolder.
  - Open the collapsible **Source & license** section to tag every imported image with a source name, URL, license, and attribution; blank fields fall back to scraper sidecars or EXIF ([details](provenance.md)).
  - Folder imports check free disk space upfront and fail immediately (listing free vs. required sizes) rather than stopping partway through. Once started, the dialog closes with **Import submitted** and runs in the background; when it ends, a toast reports the summary, an **Import failed:** reason, or a canceled notice (images already imported are kept). Imports started from the File Browser behave the same way.

### Rescanning from disk

- **Reconcile `images/`** — Click **Rescan** on a dataset card or **Add images → Rescan from disk** in the gallery to register new files on disk (generating thumbnails), apply added or updated `.txt` captions, and report missing files in a summary toast without deleting database records.
- **Same-name extensions** — If two dropped-in files differ only by extension (`photo.png` and `photo.jpg`), Crucible renames one to `photo_001.jpg` so their preview thumbnails do not overwrite each other. The summary toast notes how many files were renamed.
- **Auto-rescan and status** — Turn on **Auto-rescan dataset on open** in Settings to rescan whenever you open a dataset. While a rescan runs, **Add images** reads *Rescanning…*. If a rescan fails or is canceled, a toast explains why and **Rescan** becomes available immediately.
- **Flat `images/` layout only** — Rescan reads only the dataset's own `images/` folder and ignores subdirectories you create inside it. Dropping files directly into `images/` and rescanning is supported; manually rearranging registered files into custom subdirectories is not (rescan reports them missing until you move them back, and the File Browser blocks moving registered files into subdirectories → [details](file-browser.md)).
- **External symlinks and junctions** — Links inside a dataset that point outside the datasets folder are not supported. Rescan registers them, but full-size viewing and editing tools refuse them with *The file resolves outside the datasets folder* so nothing outside is overwritten. To store data on another drive, symlink the **entire datasets folder** instead.

### Importing captions and videos

- **Import captions** — Click **Import captions** on a dataset card to pick a folder of `.txt` files; Crucible matches them to images by filename and overwrites existing captions.
- **Drop a `.txt` file** — Drag a `.txt` file onto a gallery card or onto the caption box in Image Detail to set that image's caption.
- **Videos** — Videos are stored as separate *sources* in their own folder, counted apart from images, and turned into frames on demand. Select cards in the **Videos** strip to extract frames or delete them; the `Delete` key works there too, deferring to any active image selection ([details](video.md)).
