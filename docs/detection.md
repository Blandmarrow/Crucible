# Object Detection

Locate and segment objects in your images — to crop to a subject, build **loss masks** (masks that tell a trainer which pixels to ignore during training), or locate watermarks. Four models are available: Florence-2 (bounding boxes), NudeNet (body parts), Grounded SAM 2.1, and SAM 3 (segmentation masks).

Available from: **Detect** in the gallery selection bar's **More** menu (or pinned directly via **More → Customize bar…**), the **Image Detail** page, and the **Detections** tab on **Bulk Edit**.

Detection runs in the background: the **Detect** dialog closes as soon as the job queues (progress shows in the top job bar), so you can queue another run right away. Queued jobs run one after another.

## Florence-2 (bounding boxes)

| Task | Description |
|---|---|
| **Object Detection** (`<OD>`) | Fixed-vocabulary detection — finds categories the model was trained on with no prompt needed |
| **Grounded Caption (draw boxes around phrases)** (`<CAPTION_TO_PHRASE_GROUNDING>`) | Draws boxes around noun phrases in a text prompt; use **Use each image's existing caption as prompt** to ground each image's own caption automatically |

Available from **Detect** in the gallery selection bar's **More** menu, and from the **More** section on the **Captioning** page when a Florence-2 model is selected.

## NudeNet (body-part detection)

An **ONNX** (lightweight, cross-platform model format) body-part detector that outputs labeled bounding boxes for exposed skin, clothing, and similar regions. Runs on CPU only — no GPU required. Adjust the **Min confidence** slider (default `0.5`) to control sensitivity.

Available on all three Detect surfaces (gallery selection bar, **Image Detail**, and **Bulk Edit → Detections**). NudeNet needs no prompt or task selection; choosing it replaces the Task dropdown with the **Min confidence** slider.

## Grounded SAM 2.1 (segmentation masks)

A two-stage pipeline: **Grounding DINO** localizes objects from a text description, then **SAM 2** generates a pixel-level segmentation mask for each region.

| Mode | Description |
|---|---|
| **Text prompt** | Describe what to segment; separate multiple targets with commas (for example, `face, hand, watermark`) to detect all of them in one run, each labeled with its phrase |
| **Point prompts** | Click **SAM Points** on the **Image Detail** page toolbar to place foreground points (left-click) and background points (right-click), then run |

Masks render as semi-transparent polygon overlays alongside their bounding boxes.

Adjust **DINO box confidence** in **Settings → Quality Thresholds** (default `0.35`) to control how confident Grounding DINO must be before passing a box to SAM 2 — lower values return more detections, while higher values return fewer, stricter matches.

## SAM 3 (text-prompt segmentation)

Native open-vocabulary segmentation: enter a phrase (such as `a person's face`) and SAM 3 finds and masks **every instance** in one pass, with no separate detector stage and typically stronger recall on concept prompts than Grounding DINO + SAM 2. Separate multiple phrases with commas (`face, hand, watermark`) to detect them together, each labeled with its phrase. SAM 3 uses text prompts only (point prompts remain a SAM 2 feature).

Adjust **SAM 3 confidence** in **Settings → Quality Thresholds** (default `0.5`) to set the minimum confidence for keeping a mask.

SAM 3 requires two manual setup steps (both offered by `manage` setup/update):

1. Install the `sam3` package: `pip install git+https://github.com/facebookresearch/sam3.git`
2. Download `sam3.safetensors` (~3.4 GB) from [1038lab/sam3](https://huggingface.co/1038lab/sam3) into `models/sam3/`. Only `.safetensors` checkpoints are supported.

**On Windows**, SAM 3 also requires `triton` (`pip install triton-windows`), which PyTorch does not bundle on Windows. `manage` setup/update installs it automatically; without it, loading SAM 3 fails with `ModuleNotFoundError: No module named 'triton'`. Linux PyTorch installs already include it.

## Viewing results

Detections appear in the **Detections** panel on the **Image Detail** page:

- Label chips showing per-label counts.
- An SVG overlay on the image with per-label color coding (filled polygons for SAM 2 / SAM 3, bounding boxes for all models).
- Click any label chip to toggle its boxes and masks on or off.
- Click the eye icon in the toolbar to hide or show all detections at once.

The detection dialog includes an **Overwrite existing detections** toggle (on by default); uncheck it to append new detections without clearing prior ones. Re-running a model replaces only **that model's** detections, so detections from other models — and manual detections — remain intact. If detection fails on an image (for example, an unreadable file or out-of-VRAM error), its existing detections are preserved.

> **Rotated photos:** Detections run in the same **EXIF orientation** (camera rotation metadata) frame used by the rest of the app, so overlays align with the subject on rotated photos. If an older detection looks misaligned on a rotated image, re-run detection on that image.

## Locating watermarks

The batch **watermark** score (from **Score images** or **Score** on the gallery selection bar) detects *whether* an image has a watermark, not *where* it sits. To locate the region, run a text-prompt detection (SAM 2, SAM 3, or Florence-2 **Grounded Caption (draw boxes around phrases)**) with a prompt such as `watermark. text. logo.`. Located regions appear on the **Image Detail** overlay with the same edit and delete controls as other detections.

With one of these grounding tasks selected, the detect dialog displays **Sync watermark flag from results**. When checked, Crucible updates each scanned image's watermark flag from the run: images with a located region are flagged, and images scanned clean have the flag cleared. Only scanned images change — failed images keep their previous flag, and uncaptioned images are untouched during caption-as-prompt runs. Re-running with a sharper prompt corrects earlier false positives, and watermark counts on the **Stats** page update automatically. Watermark flags set by detection are skipped by **Re-flag from stored scores…** on **Health** so changing the CLIP watermark threshold does not overwrite them (until CLIP watermark scoring runs again).

A typical workflow: filter the gallery to watermarked images → detect with sync enabled → inspect the overlay → [exclude the watermark region from the loss mask](export.md#loss-masks-masked-training-loss) on export (or paint it out with [Watermark removal](editing.md#watermark-removal)).

## Managing detections

Every detection in the **Detections** panel is an editable row so you can fix individual errors without re-running detection:

- **Rename** — click a detection's label to edit it inline (Enter saves, Esc cancels).
- **Delete** — click the trash icon to remove one detection immediately (no confirmation prompt, since detections can be re-run).
- **Merge** — check two or more rows and click **Merge N → {label}** to combine them into a single detection (covering all boxes and unioning masks) under the first selected row's label.
- **Draw a box manually** — click **Draw Box** in the toolbar, drag a rectangle on the image, and enter a label. Check **Refine with SAM** to convert the box into a segmentation mask with SAM 2 (GPU host only); leave it unchecked to store the plain rectangle. Draw mode stays active for annotating multiple boxes; press Esc to exit.
- **Refine a mask** — click the **Refine mask with point prompts** icon button on any masked detection, place foreground (left-click) and background (right-click) points, then click **Apply** to re-segment with SAM 2 (GPU host only).
- **Crop from Detections** — opens the crop tool with a padded box around currently visible detections. With an aspect preset selected, the box expands where space allows rather than cutting into the subject. See [Crop](editing.md#crop).

Manually drawn, refined, and merged detections are tagged `manual` so automatic detection re-runs never overwrite them.

## Running & bulk-deleting detections

The **Detections** tab on **Bulk Edit** provides two panels that follow the page's shared Scope selector (all images, subfolder, quality-flag exclusions, or current selection):

- **Run Detection** — queue Florence-2, NudeNet, Grounded SAM 2.1 (text prompt), or SAM 3 across the scope, with optional watermark-flag sync. You can queue multiple runs back to back. (SAM 2 point prompts stay per-image on **Image Detail**.)
- **Delete Detections** — remove detections across many images without touching the images themselves. Filter by **label**, **model**, and/or a **score below** threshold (unscored and manual detections never match a score filter). A live count previews matching detections before a confirmation dialog executes the delete.

## Crop to detected subject

Batch-crop images around their detections to turn wide scenes into tight subject crops before training:

- **Detection labels** — pick which labels drive the crop (none selected uses all labels); images without a matching detection are skipped and reported.
- **Crop box** — choose *Union of all matches* (one rectangle covering every matching detection) or *Largest match* (the single largest detection).
- **Padding %** — expands the crop rectangle on each side by a percentage of its own size.
- **Aspect ratio** — optional grow-only snap that expands (never shrinks) toward the chosen ratio, clamped to the image bounds; if the subject cannot fit inside a rectangle of that ratio, the ratio relaxes rather than cutting the subject.
- **Output mode** — **Replace** or **New file** (`{stem}_crop{ext}`), as in upscaling. In **New file** mode, you can also pick a **destination subfolder** (*Same as source*, dataset root, an existing subfolder, or a new one) to keep crops separate from originals.
- **Summary** — a completion toast reports cropped, skipped (no detections), unchanged (detection already spans the whole image), and failed counts, naming up to three failed files and the first reason (also kept on **Logs**).

Available from: **Crop** in the gallery selection bar's **More** menu, the **Crop to Subject** tab on **Bulk Edit**, and **Crop to Subject** in the **Image Detail** page toolbar (shown only when the image has detections, listing only that image's labels).

### How cropping affects detections

- **Replace-mode crops** (manual crop, replace + upscale, batch aspect crop, or Crop to Subject) automatically remap existing detections into the new crop frame so boxes and masks stay aligned. Detections completely outside the crop are removed.
- **Remapping is geometric, not label-scoped** — the label you crop to chooses the crop rectangle, and every detection that still overlaps that rectangle survives. A full-frame detection (such as a `background` mask covering the whole image) remains as a full-frame detection on the crop; delete it manually if you do not need it.
- **New-file crops** leave the original image and its detections untouched and create a new image with no detections — run detection on the new copy if you need boxes or masks on it.
