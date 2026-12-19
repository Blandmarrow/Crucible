# Compare

View two to four images side by side, or overlay two images in one frame, with linked zoom and pan on the exact same spot. Use Compare to pick the sharpest near-duplicate, check whether an upscale or color grade improved an image, or choose between ComfyUI outputs for the same prompt.

Available from: the **Compare** button in the gallery selection toolbar, the **Compare** menu on any image detail page, and the **Compare** button on each duplicate group of the **Score images** page. There is no sidebar item because every comparison starts from selected images. Click **`? Guide`** in the toolbar for a quick summary.

## Opening a comparison

1. In the gallery, select two or more images (up to 100).
2. Click **Compare** in the selection toolbar.

Images appear in the order you selected them, and selections can span multiple datasets. Sets of two to four images open in **Side by side** mode by default (or **A/B** if you used it last); larger sets open in [Grid](#grid) mode.

**In split view**, Compare opens in the *other* pane so your gallery stays visible. Change your selection and click **Compare** again to swap in a new set. Without split view, Compare replaces the gallery and your browser's Back button returns you where you left off.

The page URL stores the compared image IDs, so reloading or bookmarking brings back the same set.

**Back**, at the left of the toolbar, returns to where you opened the comparison: the gallery, the image detail page, or **Score images** for a duplicate group. Removing or reordering panes does not add history steps, so one click returns directly. In split view, or after opening a bookmark, **Back** goes to the first image's gallery (or **Score images** for duplicate groups).

**From a duplicate group:** Click **Compare** on any group on **Score images** to open it side by side—best-first when every image shares one aesthetic model—with a **Keep this one** button under each image (see [Acting on images](#acting-on-images)).

**From an image detail page:** Use the **Compare** menu next to **Select**:

- **With selection** compares this image with your current selection. This image appears first, followed by the selected images in order. Select images in the gallery, or press **Select** (`Space`) as you step through images.
- **With neighbours** compares the previous image, the current image, and the next image in gallery order (requires opening the image from the gallery; compares two images at either end).

Any unavailable option is grayed out—hover over it to see why. In split view, the comparison opens in the other pane.

## Zooming and panning

Zoom and pan stay **linked** across every pane:

- **Scroll** over any image to zoom around the cursor.
- **Drag** to pan.
- **Double-click** to toggle between fitting the whole image and `100%` actual size (`1:1` — one screen pixel per image pixel) at the clicked point.
- With a pane focused (click it or press `Tab`): **`+`** and **`−`** zoom, the **arrow keys** pan, and **`0`** resets to fit.
- The toolbar provides the same zoom buttons and a zoom readout. **`100%`** displays the first image (or Image A in A/B mode) at actual size (`1:1`).

By default, every pane shows **the same area of the picture** regardless of resolution, so a 1024 px original and a 2048 px upscale line up exactly. Two toggles adjust rendering and are saved per browser:

- **Match pixels** scales every image to match the first image's pixel density, making higher-resolution images appear larger so you can judge true size differences.
- **Pixelated** disables browser smoothing past `100%` so you see hard, individual pixels—ideal for inspecting upscaler detail.

## A/B: two images in one frame

Click **A/B** in the toolbar to overlay two images in one frame. Pick them with the **A** and **B** dropdowns; picking the image already assigned to the other slot swaps them. Linked zoom, pan, keyboard shortcuts, and **Pixelated** all work here.

Choose how to compare them beside the dropdowns:

- **Swipe:** Shows A on the left of a divider and B on the right. Drag the round handle, or `Tab` to it and use the left and right arrow keys.
- **Flip:** Shows A until you hold **`Space`** (or the **Hold to show B** button) to reveal B. Subtle changes often stand out faster in a flip than side by side.
- **Difference:** Blends B over A so identical pixels turn black and only differences show up. Images of different sizes are scaled to one frame first, so fine noise can also appear as differences.

If A and B have different aspect ratios, B is stretched to fit A's frame and a note warns that the overlay is approximate; crops are not aligned automatically. Both the view mode and the A/B method are remembered per browser.

## Grid

Comparisons of more than four images open in **Grid** mode, showing every image in equal cells with its filename and aesthetic score. Click **Grid** in the toolbar to switch any set to grid view, and choose **Columns** (`Auto` or a fixed count).

Click images to select up to four, then click **Compare ticked** to open them side by side. Click **Back to all** below the panes to return to the full set.

## Exporting a contact sheet

Click **Export sheet** to save all images in the comparison as a single grid image. Choose which text lines appear under each cell (a title line, filename, dimensions and format, aesthetic score, and one line of caption), pick the cell width, dark or light background, and **PNG** (exact) or **JPEG** (smaller), then click **Download**.

In **Side by side** mode, click **Export current view** to save the visible panes in one row, cropped to your current zoom region and scaled to fill each cell. With **Pixelated** enabled, exports preserve hard pixel edges. Crops are exact for images with the same aspect ratio; with **Match pixels** enabled or mixed aspect ratios, secondary panes' crops may differ slightly from the screen.

Crucible renders sheets from the full-size source files and downloads them straight to your computer—they are never added to a dataset. Sheets are capped at 100 images, 16,000 pixels on the longest side, and 64 million total pixels (100 images at 512 px cells fit); if your settings exceed these limits, the dialog warns you. Rendering 100 large images takes a few seconds.

## What each pane shows

Under each image, Crucible displays its filename, pixel dimensions, file size, format, and aesthetic score with its model name. A **stale** tag means the image was edited in place after scoring (see [Stale scores](reading-scores.md#stale-scores)). Comparisons spanning multiple datasets show each image's dataset name. Click the caption line to expand the full caption.

When values differ across panes, the winner is labeled: **most px** beside the largest image, and **best** beside the highest aesthetic score. Scores are labeled **best** only when every image was scored by the same model, because the two aesthetic scales are not comparable ([Choosing the aesthetic model](reading-scores.md#choosing-the-aesthetic-model)).

## Changing the comparison

Each pane has action buttons in its top-right corner:

- **Open:** Opens the image detail view (in the other pane when using split view, keeping Compare visible).
- **Move left:** Swaps the pane with the one to its left.
- **Labels** and **Delete:** See below.
- **Remove:** Drops the image from the comparison without touching the file (a comparison needs at least two images).

If some images in the URL no longer exist (deleted since, or from a link on another install), a note below the panes reports how many were skipped (`"{N} missing image was skipped."` or `"{N} missing images were skipped."`).

## Acting on images

- **Labels:** Opens your [labels](labels.md) list so you can check or uncheck labels for that image. Active labels appear below the pane.
- **Delete:** Permanently deletes the image, its file, and its caption from the dataset after confirmation, then continues comparing the remaining images.
- **Keep this one:** Appears under each image when you open a duplicate group from **Score images**. After confirmation, it keeps that image and deletes every other image in the group. It appears only while the full group is loaded—removing an image hides the button so unremoved images are not left with stale duplicate flags. Re-open the group from **Score images** to restore it.
