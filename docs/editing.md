# Batch Editing & Image Processing

Apply edits across many images at once, or run ML-based image processing tools on individual images or batches.

Available from: the gallery selection bar, the **Bulk Edit** sidebar page (click **`? Guide`** in the header for a quick overview), and the **Image Detail** page toolbar. Most selection-bar tools start under **More**; use **More → Customize bar…** to pin any of them directly to the bar ([details](gallery.md#browsing-images)).

## Batch Operations

Select images in the gallery by clicking their checkboxes, **shift+click** to extend a contiguous range (a new shift+click replaces the previous range without clearing independently selected images), or press **Space** on the **Image Detail** page. Selections persist as you switch datasets; the selection bar and action dialogs show a **per-dataset badge breakdown** (images from other datasets appear in amber as a warning).

On **Bulk Edit**, caption editing, upscaling, LUT grading, detection, detection-cropping, thumbnail regeneration, and renaming all share a **quality flag exclusion** filter to skip flagged images without deleting them (the **Delete** tab flips this filter to target flagged images instead).

- **Batch caption & pipeline** — run a single captioning model on the selection from the selection bar's **Caption** button, or switch to the **Captioning** page with **Scope** set to *Selected* for multi-step pipelines and full post-processing options.
- **Batch score** (**Score**) — run technical, aesthetic, watermark, CLIP, or DINOv2 scoring on the selection, with an optional collapsible style-similarity section → [details](scoring.md) · [style similarity](style-similarity.md).
- **Batch upscale** — upscale selected images using any installed upscale model.
- **Batch LUT** — apply a **LUT** (color lookup table) to selected images at a chosen blend intensity.
- **Batch detect** — run Florence-2 object detection or phrase grounding, NudeNet body-part detection, or Grounded SAM 2.1 / SAM 3 segmentation on the selection.
- **Crop to detected subject** — batch-crop selected images around their detection boxes with padding and aspect-ratio snap → [details](detection.md#crop-to-detected-subject).
- **Remove watermark** (**Remove WM**) — paint detected regions out of the selected images instead of cropping them off → [details](#watermark-removal).
- **Edit captions** — **Prepend**, **Append**, **Remove**, **Find & Replace**, or **Clear** captions from the selection bar's **Edit** button or the **Edit Captions** tab on **Bulk Edit** (which adds subfolder and quality-flag filters). **Clear** prompts for confirmation, then empties each caption and deletes its `.txt` file; it cannot be undone unless you have a [snapshot](versioning.md). Any operation that leaves a caption empty — including clearing it manually — deletes the `.txt` file instead of leaving an empty sidecar.
- **Caption find-replace** — search and replace across captions with optional regular expressions. Check **Whole words only** (for Remove and Find & Replace) for case-sensitive whole-word matching: replacing `"cat"` skips `"category"` and `"Cat"`, and removing a word tidies stray commas. Checking **Use regular expression** turns off **Whole words only**, since regex defines its own boundaries. Invalid regex shows **Invalid regex: …** and keeps the dialog open without modifying anything; `"No captions matched"` means a valid pattern found no matches.
- **Merge tags** — remove redundant tags inside each selected caption (such as `tail` when `long tail` is present) and collapse exact duplicates; also available per image on **Image Detail** → [details](tag-consolidation.md).
- **Set source/license** — bulk-update source name, source URL, license, and attribution. Each field supports **Keep**, **Set**, or **Inherit** (clear so the image follows its dataset default) → [details](provenance.md).
- **Re-extract frames** — re-cut selected video frames from their source video at full resolution, replacing triage-sized frames in place → [details](video-reextract.md).
- **Bulk rename** — rename matching images sequentially (`{slug}_001.ext`, `_002`, …).
- **Regenerate thumbnails** — rebuild gallery preview images from the **Thumbnails** tab on **Bulk Edit** or **Thumbnails** on the selection bar. If the disk lacks space to write thumbnails, Crucible rejects the run up front instead of failing image by image.
- **Bulk delete** — permanently delete selected images from the dataset and disk.

## Image Processing

### Output formats, previews, and errors

These shared rules apply across Upscaling, LUT Color Grading, Watermark removal, and Crop:

- **Replace vs. New file** — **Replace** overwrites the original image in place; **New file** adds a separate processed copy to the dataset and leaves the original untouched.
- **WebP and JPEG fidelity** — in-place and copy edits save JPEG at `quality=95` with full chroma (`subsampling=0`), preserve lossless `.webp` inputs as lossless WebP, and save lossy `.webp` inputs at high quality (`quality=95, method=6`) instead of Pillow's lossy default.
- **BMP, GIF, TIFF, and AVIF** — these formats cannot be written back directly, so processed output saves as **PNG** and the image is renamed to match. If an untracked file on disk already uses that `.png` name, batch jobs skip that image rather than overwriting it (and single-image Crop + upscale stops with an error naming the file).
- **Dataset folder safety** — Crucible refuses to process any file that resolves outside the datasets folder (for example, through a symlink), protecting files outside your datasets → [details](datasets.md#getting-images-in).
- **Single-image failures** — when Upscale or LUT fails from **Image Detail**, the error explains why and the panel stays open so you can adjust settings or pick another model.
- **Batch summaries and stale previews** — every batch job reports how many images succeeded, were skipped, or failed, naming up to three failed files and the first error reason (also preserved on the **Logs** page). If gallery thumbnails fail to rebuild (such as on a full disk or read-only `thumbnails/` folder), your processed images are still saved safely on disk; a separate warning counts out-of-date previews, which you can fix anytime with **Bulk Edit → Thumbnails**.

### Upscaling

ML-based upscaling via [`spandrel`](https://github.com/chaiNNer-org/spandrel), which auto-detects model architectures from model files:

- Supports RealESRGAN/RRDB, SwinIR, HAT, OmniSR, and any other architecture `spandrel` recognizes.
- Place `.pth` or `.safetensors` models in `models/upscale_models/`, or point `UPSCALE_MODELS_DIR=` in `.env` at an existing folder.
- **1× restoration models** (denoise, deblur, JPEG-artifact removal, descreen) clean images at their original size and appear in the dropdown labeled `(1× restore)`. Upscalers show their scale factor, such as `(4×)`.
- **New file** output names copies `{stem}_upNx{ext}` (or `{stem}_1x{ext}` for 1× restoration models, and `{stem}_upscale{ext}` if the filename has no readable scale). Because a copy depicts the same picture, the next [duplicate scan](duplicates.md) usually flags the pair as duplicates.
- Optional **target width × height** upscales first, then fits the image within `W × H` while preserving its aspect ratio (scaling down or up to fit the target box).

Available from: **Upscale** in the **Image Detail** page toolbar, **Upscale** on the gallery selection bar, and the **Upscale** tab on **Bulk Edit**.

### LUT Color Grading

Apply 3D color lookup tables (`.cube` or `.3dl`) to adjust color and tone across images:

- Adjustable blend intensity from `0.0` (original) to `1.0` (full LUT).
- Place LUT files in `models/lut/`, or set `LUT_MODELS_DIR=` in `.env`.
- Supports the same **Replace** and **New file** modes as upscaling.

Available from: **LUT** in the **Image Detail** page toolbar (mutually exclusive with Crop and Upscale), **LUT** on the gallery selection bar, and the **Apply LUT** tab on **Bulk Edit**.

### Watermark removal

Paints detected regions out of an image and fills them with matching surroundings using the [LaMa](https://github.com/advimman/lama) inpainting model. Use this when a watermark sits over the subject and cannot be cropped off.

**Watermark removal is a two-step workflow.** It only paints over regions that detection already found:

1. Run detection first using **Detect** on the selection bar (or the **Detections** panel on a single image) with SAM 3, Grounded SAM 2.1 (prompt `watermark`), or Florence-2 **Grounded Caption (draw boxes around phrases)**. Check **Sync watermark flag from results** so flagged images are easy to find afterward.
2. Review the detections, then run **Remove Watermark**. Leave all label chips unselected to paint out every detection, or pick specific labels.

Options and behavior:

- **Mask padding px** (default `6`) expands the painted area. Semi-transparent watermarks often extend slightly past the mask edge — raise padding and re-run if a faint halo remains.
- **Output mode** defaults to **Replace original**. Choose **New file** to save a `{stem}_nowm` copy while leaving the original untouched.
- **Detection and flag cleanup** — in **Replace original** mode, painted-out detections are deleted. The watermark flag clears only if no detections remain on the image (if other detections remain, the flag stays because Crucible cannot tell whether they are watermarks). In **New file** mode, the original keeps its detections and watermark flag.
- **Stale scores** — replaced images are marked **scores stale** because their pixels changed. Existing scores stay visible with a stale marker until you re-run scoring.
- **First-run download & low-VRAM fallback** — Crucible downloads the LaMa model (~196 MB) automatically on first use, showing progress in the job bar. It runs fast on a GPU and takes several seconds to about a minute per image on CPU. Crops cap at `1536 px` and automatically retry at `768 px` on a GPU out-of-memory error; when that fallback triggers, the completion toast switches to an amber warning reporting how many images were downscaled to `768 px` due to low VRAM.
- **Skip reasons** — batch runs separate skips into *no detections* (nothing to paint) and *name already taken* (an untracked `.png` collision).

Available from: **Remove Watermark** in the **Image Detail** page toolbar (shown when the image has detections) and **Remove WM** on the gallery selection bar.

### Crop

Click **Crop** in the **Image Detail** page toolbar to draw a crop box over the image:

- **Shape the box** — drag inside to move it, drag an edge or corner to resize it, or click the box and nudge it with the arrow keys.
- **Aspect ratio** — **Free** resizes width and height independently; a preset (`1:1`, `4:3`, `16:9`, `3:2`, `9:16`) locks the shape while dragging and reshapes your current box around its center.
- **Exact coordinates** — the **Box** row beneath the toolbar shows X, Y, W, and H in image pixels. Edit them directly for pixel-accurate crops; with a preset active, editing W updates H to match and vice versa.
- **Resize to** — optional output dimensions applied after cropping. Enter only W or only H to preserve the crop's aspect ratio; enter both to lock the crop box to that ratio so the image never stretches.
- **Output mode** — by default, crops save as a new image (`{name}_crop`) and open immediately. Check **Replace** to overwrite the original instead.
- **Crop + upscale** — select an upscale model to crop and upscale in one step.
- **Crop from Detections** — opens the crop tool pre-sized around the image's visible detections → [details](detection.md#managing-detections).
