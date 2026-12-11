# Batch Editing & Image Processing

Operations that act on many images at once, and the ML-based image processing tools.

Available from: the selection bar in the gallery, the **Bulk Edit** sidebar item, and the Image Detail page toolbar. Most of the selection bar's tools here start under its **More** menu; **More → Customize bar…** puts any of them on the bar itself ([details](gallery.md#browsing-images)).

## Batch Operations

Select any images in the gallery (checkbox click), **shift+click** a checkbox to extend the selection as a contiguous range (re-shift-clicking replaces the previous range without affecting independently-selected images outside it), or use **Space** while viewing an image in the detail view. Selections persist across dataset navigation — the selection toolbar and every action modal show a **per-dataset badge breakdown** so you can always see which datasets your selected images come from (images from a dataset other than the current one are highlighted in amber as a warning).

Bulk score, upscale, LUT, detect, detection-crop, watermark-removal, thumbnail regeneration, and rename operations all support a **quality flag exclusion** filter to skip flagged images without deleting them.

- **Batch caption** — run any captioning model on the selection with all the same options as the full-dataset run
- **Batch caption pipeline** — run a multi-step captioning pipeline on the selection (same as the full-dataset pipeline, scoped to selected images)
- **Batch score** (the **Score** button) — run technical, aesthetic, watermark, CLIP embedding, DINOv2 embedding, and/or DINOv2 per-layer embedding scoring on the selection; includes a collapsible style-similarity section to score cosine similarity against reference images (scoped to the selection) → [details](scoring.md) · [style similarity](style-similarity.md)
- **Batch upscale** — upscale selected images using any installed upscale model
- **Batch LUT** — apply a LUT to selected images with a chosen intensity
- **Batch detect** — run Florence-2 object detection or phrase grounding, NudeNet body-part detection, or Grounded SAM 2.1 / SAM 3 text-prompt segmentation on the selection
- **Crop to detected subject** — batch-crop selected images to their detection boxes with padding and aspect-ratio snap → [details](detection.md#crop-to-detected-subject)
- **Remove watermark** (**Remove WM** on the selection bar) — paint the selection's detected regions out of the images entirely, instead of cropping them off → [details](#watermark-removal)
- **Edit captions** — **Prepend** or **Append** text, **Remove** a piece of text, **Find & Replace**, or **Clear** every caption in scope, from the **Edit** button in the selection toolbar or the captions tab of the Bulk Edit page (which adds the subfolder and quality-flag filters). **Clear** asks you to confirm first, then empties each caption and deletes its `.txt` file; it can't be undone unless a [snapshot](versioning.md) holds the captions. Whatever leaves a caption empty — Clear, a Remove or Find & Replace that removes everything, or blanking a caption by hand — deletes its `.txt` rather than leaving an empty file
- **Caption find-replace** — regex-capable search-and-replace across caption text for a whole dataset or a selection. Tick **Whole words only** (for Remove and Find & Replace) to match the text as a whole word, with case mattering: replacing "cat" then leaves "category" and "Cat" alone, and a removal also tidies the commas it leaves. Without it, the text is matched anywhere, even inside a longer word; while **Use regular expression** is ticked the box is off, since a pattern says its own boundaries. A pattern that is not a valid regular expression is reported as **Invalid regex: …** and changes nothing; the dialog stays open with your pattern and selection so you can fix it. "No captions matched" only ever means a valid pattern found nothing
- **Merge tags** — drop redundant tags within each selected caption (e.g. `tail` when `long tail` is present) and collapse exact duplicates; also available per-image from the detail view → [details](tag-consolidation.md)
- **Set source/license** — write source name, source URL, license, and attribution across the selection. Each field has its own mode: **Keep** (leave it alone), **Set** (write this value), or **Inherit** (clear it so the image follows its dataset default) → [details](provenance.md)
- **Re-extract frames** — re-cut selected video frames from their source at full resolution, replacing the triage-sized files in place → [details](video-reextract.md)
- **Bulk rename** — rename matching images to a sequential base name pattern (`{slug}_001.ext`, `_002`, …)
- **Regenerate thumbnails** — re-cut the small preview the gallery draws for every image in the scope. Use it when an upscale, LUT, crop or frame re-extraction reported that some previews are out of date: those images are already correct on disk, only the preview is stale. Available from the **Thumbnails** tab on the Bulk Edit page and **Thumbnails** on the selection bar. If the disk is too full to write them, the run is refused up front with a message rather than failing image by image
- **Bulk delete** — remove selected images from the dataset and disk

## Image Processing

The tools below report an image they could not process instead of calling the run a success. When an upscale or LUT started from an image's detail view fails, the error message says why and the tool stays open, so you can try another model or setting. A file that resolves outside the datasets folder, through a link inside the dataset, is always refused, so nothing outside the folder is overwritten → [details](datasets.md#getting-images-in)

### Upscaling

ML-based image upscaling via the [`spandrel`](https://github.com/chaiNNer-org/spandrel) library, which auto-detects architecture from model files:
- Supported architectures: RealESRGAN/RRDB, SwinIR, HAT, OmniSR, and more (anything spandrel recognises)
- Place `.pth` or `.safetensors` model files in `models/upscale_models/` — or point `UPSCALE_MODELS_DIR=` in `.env` at an existing models folder
- **1× restoration models** (denoise, deblur, JPEG-artifact removal, descreen) work here too — they clean the image up at its original size instead of enlarging it. The model dropdown labels them `(1× restore)`; anything else shows its scale, e.g. `(4×)`
- Two output modes: **Replace** (overwrites source image, updates DB record) or **New file** (creates a new DB record, named `{stem}_upNx{ext}` — or `{stem}_1x{ext}` for a 1× restoration model, and `{stem}_upscale{ext}` when the scale cannot be read from the model's filename). A new file is the same picture as its original, so the next [duplicate scan](duplicates.md) will usually list the two as duplicates
- Optional target width × height — upscales first, then resizes down to fit, preserving aspect ratio
- BMP, GIF, TIFF and AVIF cannot be written back, so the result is saved as **PNG** and the image is renamed to match — same as LUT grading. If a file of that name is already sitting in the folder untracked, the image is skipped (the job carries on) rather than overwriting it
- The run reports how many images it upscaled, skipped and failed when it finishes. When some failed, it names up to three of them and the first reason, and the **Logs** page keeps that line after you reload. If it could not rebuild some of the small gallery previews — usually because the disk is full or the `thumbnails/` folder is read-only — the upscaled images are still correct and saved, and you get a separate warning saying how many previews are out of date. **Bulk Edit → Thumbnails** repairs them

Available from: the **Upscale** button in the ImageDetailPage toolbar, **Upscale** on the gallery selection bar, and the **Upscale** tab on the Bulk Edit page.

### LUT Color Grading

Apply 3D colour look-up tables (`.cube` or `.3dl`) to images:
- Adjustable blend intensity (0.0 – 1.0) — 0 = original, 1 = full LUT applied
- Place LUT files in `models/lut/` — or set `LUT_MODELS_DIR=` in `.env`
- Same **Replace** / **New file** output modes as upscaling
- Like upscaling, the run reports how many images it graded, skipped and failed, and warns separately if some gallery previews could not be rebuilt — the graded images are still correct, and **Bulk Edit → Thumbnails** repairs the previews

Available from: the **LUT** button in the ImageDetailPage toolbar (mutually exclusive with Crop and Upscale), **LUT** on the gallery selection bar, and the **Apply LUT** tab on the Bulk Edit page.

### Watermark removal

Paints a detected region out of the image and fills it in with plausible surroundings, using the [LaMa](https://github.com/advimman/lama) inpainting model. Use it when the watermark sits in the middle of the picture and cropping it off would take the subject with it.

**It is a two-step flow, and the first step is detection.** This tool does not look for anything — it paints out what a detection run already found:

1. Run a detection pass over the images: **Detect** on the selection bar (or the Detections panel on a single image), using SAM 3 or Grounded SAM 2.1 with the text prompt `watermark`, or Florence-2 phrase grounding. Tick **sync watermark flag** so the flagged images are easy to find afterwards.
2. Check what it found, then run **Remove Watermark**. Leave the label chips unselected to paint out every detection, or pick specific labels.

Options and behaviour:
- **Mask padding px** (default 6) grows the painted area. Semi-transparent watermarks bleed past the edge a segmentation model draws, so if a faint halo survives the first run, raise this and run it again
- Two output modes: **Replace original** (the default here — the point is usually to fix the image) or **New file**, which writes a `{stem}_nowm` copy and leaves the original untouched
- On success the consumed detections are **deleted** — the region they named no longer contains anything. The image's watermark flag is cleared once nothing detected remains on it; if you painted out only some labels and other detections survive, the flag stays, because nothing here can tell whether what is left is a watermark. In New file mode nothing is consumed: the original still has the watermark, so it keeps its detections and its flag
- The image is marked **scores stale**, because its watermark and quality scores were measured against pixels that no longer exist. The old numbers stay visible but flagged until you re-run scoring
- **The first run downloads the model** — about 196 MB, into `models_cache/`. Progress shows in the job pill. On a CPU-only machine expect seconds to a minute or so per image; on a GPU it is fast
- BMP, GIF, TIFF and AVIF cannot be written back, so the result is saved as **PNG** and the image renamed to match — same as upscaling and LUT grading
- Like those, the run reports how many images it painted, skipped and failed (naming the failed files and why), and warns separately if some gallery previews could not be rebuilt. Skips are reported by reason: *no detections* is the detection pass finding nothing to paint, while *name already taken* means an untracked file already occupies the `.png` the result would be saved as — that image is left completely alone

Available from: the **Remove Watermark** button in the Image Detail page toolbar (shown once the image has detections) and **Remove WM** on the gallery selection bar.

### Crop

The **Crop** button in the Image Detail page toolbar draws a box over the image:

- **Shape the box** — drag inside it to move it, drag an edge or corner to resize it. The arrow keys nudge it too, once you click it
- **Aspect ratio** — **Free** lets you resize width and height on their own; a preset (1:1, 4:3, 16:9, 3:2, 9:16) keeps the box in that shape while you drag. Picking a preset reshapes the box you have around its centre
- **Exact numbers** — the **Box** row under the toolbar shows the box's X, Y, W and H in the image's own pixels. Type into them for an exact crop; with a preset on, typing W sets H to match, and the other way round
- **Resize to** — optional output size. The cropped part is scaled to it after cutting. Fill in only W or only H to keep the shape; fill in both and the box locks to that shape, so the result is never stretched
- **Where it goes** — by default the crop is saved as a new image (`{name}_crop`) and the page opens it; tick **Replace** to overwrite the source instead
- **Crop + upscale** — pick an upscale model to crop and upscale in one step. Replace + upscale on a BMP/GIF/TIFF/AVIF saves as PNG (above); it is refused with a message naming the file if something untracked already occupies that name
- **Crop from Detections** opens the tool with the box around the image's visible detections → [details](detection.md#managing-detections)
