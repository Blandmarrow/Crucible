# Export

Export packages your curated dataset into a training-ready folder structure. Click **`? Guide`** in the top right of the Export page for a quick overview of the workflow.

Three export formats are supported, all sharing the same filtering and processing options:

| Format | Use case |
|---|---|
| **Kohya** | Kohya SS LoRA or full fine-tune training |
| **AI Toolkit** | AI Toolkit training |
| **Plain folder** | Any other framework (`images/` + `captions.jsonl`) |

## Per-export options

### Filtering images

- **Fixed image set** — When you arrive via **Export this Set** on an active set chip in the [Gallery](gallery.md#filtering-and-pinning) (from Analyst Chat [fixed image sets](analyst-plan-and-run.md#live-filters-vs-fixed-image-sets) or the [Quota solver](attributes.md)), an emerald scope banner above the builder locks the export to that set (and part, such as **Keep**, **Runner-ups**, or **Extra copies**). Other filters below narrow it further; click **Switch to full dataset** to remove the lock and export from the whole dataset again.
- **Dataset attributes** — Shown inline when the dataset defines [attribute axes](attributes.md). Filter by staleness (**Any**, **Stale only**, or **Fresh only**) and per-axis value rules; Export rejects unknown axis or value keys up front so a deleted axis can never silently ship excluded images.
- **Minimum aesthetic score** — require images to meet or exceed a chosen aesthetic score (`Aesthetic ≥`).
- **Has caption** — export captioned images only.
- **Labels** — filter to images matching **Any** or **All** selected labels, or choose **Unlabeled only** to export images with no labels (shown when the dataset has labels; see [Labels](labels.md)).
- **Exclude flagged** — drop images carrying selected quality flags: Blurry, Noisy, Near-uniform, Watermarked, Duplicate, NSFW, AI artifacts, Negative phrasing, and **Gate-rejected** (**Gate-rejected** is excluded by default).
- **Minimum style similarity** — require images to meet or exceed a style similarity score (`Style similarity ≥`).
- **License filters** — **Commercial-use only**, **Exclude unlicensed images**, and **Specific licenses** filter on each image's effective license (its own value or its dataset default). **Specific licenses** includes any custom free-text licenses recorded in the dataset. **Commercial-use only** is conservative: unknown licenses are treated as not permitted → [details](licenses.md#the-license-vocabulary).
- **Exclude no-derivatives** — drops CC BY-ND images, since an export ships resized, cropped, or re-encoded copies. Only licenses known to be no-derivatives are dropped, so custom free-text licenses remain; the preview counts them so you can review before building → [details](licenses.md#export).
- **Limit to subfolders** — displays your subfolders as an indented tree with cumulative image counts:
  - Check a parent folder to include all of its subfolders (even if the parent holds no images itself), then uncheck individual subfolders to exclude them. A dash in the box means only part of that branch is selected.
  - A parent folder that directly holds images gets a **(this folder)** row so you can include or exclude those images separately from its subfolders.
  - `(root)` is listed separately, so checking a parent folder never selects it.
  - With the filter enabled and nothing checked, **Build export** stays disabled. Selections are saved as a list of folders, so subfolders added later are not checked automatically.

### Output format and resizing

- **Image format conversion** — **Keep original**, **Force PNG**, or **Force JPEG**. **Keep original** supports `.tif`/`.tiff` (saved as `TIFF`) and preserves lossless `.webp` images as lossless WebP instead of re-encoding them lossy.
- **JPEG quality** — shown when **Force JPEG** is selected, or in **Keep original** mode whenever **Resize longest side** or **Strip metadata** triggers a re-encode (labeled **JPEG / lossy WebP quality**). Accepts `1–100` (default `95`); JPEG exports always write with full chroma (`subsampling=0`), and lossy WebP exports use the chosen quality with `method=6`.
- **Resize longest side** — downscale only (`64–8192` px); smaller images are never upscaled and originals are untouched.
- **Kohya repeats** — accepts `1–1000` repeats per concept folder.
- **Caption sidecar format** — write `.txt`, `.caption`, or a single `captions.jsonl` manifest (Plain folder always uses `captions.jsonl`).
- **Export order** — follows the **Custom order** drag sequence when set, with `created_at` as tiebreaker. Numbered filenames (`0001.jpg`, `0002.jpg`, …) in Kohya and AI Toolkit formats match this order.
- **Filename collisions** — if two images would share an output filename (for example, `same.png` and `same.jpg` converted to one format), the second gets a `_001`, `_002`, … suffix so no image, caption, or mask is overwritten.
- **Strip metadata** — performs a lossless re-encode to discard embedded PNG text chunks (A1111 `parameters`, ComfyUI `workflow`/`prompt`) and EXIF (embedded camera and image metadata), even when no format conversion or resize is requested.
- **Captions only** — skips image files and exports only caption sidecars or JSONL manifests, useful for updating captions in an existing export without re-copying images.
- **Loss masks** — see [Loss masks (masked training loss)](#loss-masks-masked-training-loss).

The output folder must be an **absolute** path (for example, `D:\datasets\out` or `/home/me/out`). The **Browse…** picker always enters an absolute path; a relative path typed manually is rejected before export starts.

Before writing files, Crucible checks that the destination drive has enough free space for the exported images plus margin for sidecars, masks, and manifests. If space is short, the export is refused up front with the free and required sizes shown.

### Pre-export warnings

- **Live export preview** — shows exact will-export and excluded counts (broken down by filter reason) before you build, and flags unlicensed images, free-text licenses passing the no-derivatives filter, stale scores, or mixed aesthetic models.
- **Stale-score warning** — resizing, cropping, upscaling, grading, or re-extracting an image in place does not re-score it, so its quality flags describe old pixels and could exclude images you want to keep. The preview counts stale images and how many will ship; re-run scoring to clear the warning (advisory only, never blocks) → [details](reading-scores.md#stale-scores).
- **Mixed aesthetic models** — when aesthetic scores came from more than one model, the preview reports the split because the two scales are not comparable (and notes if a minimum-aesthetic filter applies one cutoff to both). Advisory only → [details](reading-scores.md#choosing-the-aesthetic-model).

## Provenance manifests

Every export writes two licensing manifests at the top level of the output directory in all three formats:

| File | Contents |
|---|---|
| `CREDITS.md` | Human-readable credits grouped by license, then by source. Attribution-required licenses come first. |
| `licenses.csv` | One row per exported file: `file,source_name,source_url,license,attribution` |

Both files record the **resolved** license — an image inheriting its license from the dataset shows the real value, not a blank. They are always written, even when nothing carries a license: a missing attribution file reads as "no attribution needed", which an unlicensed dataset cannot claim.

An export that stops early (canceled, or failed on an unreadable image) writes `CREDITS.partial.md` and `licenses.partial.csv` for the files already on disk. Re-exporting into the same folder replaces its manifests; a manifest describing a *different* set of files is kept intact and the new one is saved beside it as `CREDITS.2.md`. When the run finishes, the Export page lists the manifest files it wrote. See [Licenses and Credits](licenses.md#export) for manifest details and [Source & License Provenance](provenance.md) for how provenance is recorded.

Completed exports that include at least one image (including captions-only runs) also write a `.crucible-export.json` export-metadata sidecar so Crucible can link future training runs back to the export:

- **Location** — inside the concept folder for Kohya (`{repeats}_{concept}/`) and AI Toolkit (`{concept}/`), and at the export root for Plain folder. Keeping it inside the concept folder lets multiple exports share one parent directory without overwriting each other's metadata.
- **Contents** — internal IDs only (export, dataset, snapshot, and fixed image set if used), export kind, image count, captions-only / loss-mask flags, whether the dataset changed since its latest snapshot, and a UTC timestamp. It never writes host paths, dataset names, or scraped metadata.
- **Interrupted overwrites and removal** — if a re-export into the same folder is canceled or fails after writing files, any existing `.crucible-export.json` is marked stale rather than replaced until a clean export finishes. You can safely delete `.crucible-export.json` if you do not need Crucible to recognize the export later.
- **Recent exports panel** — The collapsible **Recent exports** card at the bottom of the right column lists your latest recorded exports for the dataset, showing each export's short ID, timestamp, format, image count, linked snapshot (with **clean** or **dirty** status), linked fixed image set (if any), and `.crucible-export.json` sidecar status (**sidecar ok**, **sidecar stale**, or **sidecar missing**).

## Loss masks (masked training loss)

**Loss masks** are grayscale PNGs that tell a training script which pixels to learn from: white areas train and black areas are ignored. When **Export masks** is enabled, each exported image gets a matching mask rasterized from its object detections (see [Object Detection](detection.md)), resized to match the exported image. SAM 2 and SAM 3 detections contribute precise polygon masks; bounding-box detectors (Florence-2, NudeNet) contribute filled rectangles.

Options:

- **Detection labels** — pick which labels form the mask (chips show per-label image counts); selecting none uses all labels.
- **Exclude from mask** — pick labels whose regions are always painted black, even inside a trained area and even with **Invert** on. Useful for masking out a detected watermark (see [Locating watermarks](detection.md#locating-watermarks)). Exclusion overrides inclusion; an image with only excluded regions counts as "without detections" and follows the setting below.
- **Invert** — flip the mask to train the *background* and ignore the detections.
- **Images without detections** — write a full-white mask (image trains normally; the count is reported in the job result) or skip the image entirely (reflected in the live export preview count).

Mask folder per format (filenames match the exported image stems):

| Format | Images | Masks |
|---|---|---|
| Kohya | `output_dir/{repeats}_{concept}/` | `output_dir/{repeats}_{concept}_mask/` |
| AI Toolkit | `output_dir/{concept}/` | `output_dir/{concept}_mask/` |
| Plain folder | `output_dir/images/` | `output_dir/masks/` |

### Wiring the masks into your trainer

**kohya (sd-scripts)** — masked loss requires a TOML dataset config pointing `conditioning_data_dir` at the mask folder, plus the `--masked_loss` flag:

```toml
[[datasets.subsets]]
image_dir = "C:/training/my_export/10_concept"
caption_extension = ".txt"
conditioning_data_dir = "C:/training/my_export/10_concept_mask"
num_repeats = 10
```

**ai-toolkit** — set `mask_path` on the dataset in your job config (and optionally `mask_min_value`, for example `0.1`, so masked regions keep a small residual loss):

```yaml
datasets:
  - folder_path: /training/my_export/concept
    mask_path: /training/my_export/concept_mask
    mask_min_value: 0.1
```
