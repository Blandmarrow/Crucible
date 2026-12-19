# Statistics Dashboard

Inspect your dataset's composition—score distributions, caption lengths, tag frequencies, licenses, and detection coverage—before exporting or training.

Available from: the **Stats** sidebar item on any dataset page. Click **`? Guide`** in the header for a quick overview, or use the subfolder dropdown to scope every chart to a single subfolder.

Everything on this page describes the dataset's **images**. Videos are counted separately on the dataset card — see [Videos](video.md).

## Charts and custom buckets

**Stats** provides 15+ interactive histograms covering aesthetic score, blur, noise, uniformity, color, saturation, brightness, watermark, megapixels, file size, aspect ratio, caption word length, caption token distribution, style similarity, and quality flags.

- **Caption token distribution** uses `GPT-2 BPE` tokenization (Byte Pair Encoding, the text-splitting method CLIP uses to count prompt tokens) and highlights captions that exceed the dataset's caption token limit. The default limit is CLIP's 77 tokens; when you set a custom limit, buckets divide it into quarters.
- **Top-20 tags and co-occurrence:** Shows the 20 most frequent tags (up to 500 are available in **Export Tags CSV**) alongside a `co-occurrence matrix`—a grid showing which pairs of tags appear together most often.
- **Custom histogram buckets:** Click a panel's pencil icon to set custom bucket edges. Re-bucketing runs in the browser using raw score arrays, which load when you open an editor and on future visits while custom edges are active (a brief wait on very large datasets; default panels never load them). Custom edges are saved per dataset and per panel. Click **Reset** inside a panel's edit popover to restore the default buckets.

## Summary and licenses

The **Summary** section gives you a high-level audit of scoring and licensing:

- **Score guide and coverage:** A reference table lists each metric's range, flag threshold, and method alongside coverage bars showing what percentage of images have been scored. If a dataset holds aesthetic scores from more than one model, the Aesthetic bar displays the split and notes that the scales are not comparable — see [Choosing the aesthetic model](reading-scores.md#choosing-the-aesthetic-model).
- **Licenses:** Breaks down every image by its *effective* license (the image's own license, or the dataset default it inherits) across **License**, **Commercial use**, **Images**, and **Share**. A warning badge counts images with no license at either level. Click any row—including **No license**—to browse those exact images. Only the largest license buckets appear individually; a footnote summarizes smaller tail buckets (common in scraped folders with per-image free text) and directs you to the gallery's license filter — see [Provenance](provenance.md).

## Detections and masks

The **Detections & Masks** section audits object detections and segmentation masks before they feed export or training, and live-updates while a detection job runs:

- **Overview cards:** Total detections, percentage of images with detections, distinct labels, `bounding-box-only` count (detections with a rectangle box around an object but no pixel mask), and images without detections.
- **Breakdowns and histograms:** Label distribution, per-model breakdown, detection confidence scores, detections per image, and mask coverage. Mask coverage estimates the percentage of an image a mask covers—click bars at the extremes to spot tiny (`<2%`) or full-frame (`>95%`) masks right away.

## Browsing and exporting

- **Drill down from any chart:** Click any histogram bar, quality flag card, detection bar, or license row to open a filtered thumbnail grid of matching images. Click a thumbnail to open a full-resolution **lightbox** with previous/next navigation, a **View Details →** link, and a two-step delete button. Hovering over a thumbnail in the grid also shows an inline `×` delete button.
- **`Display settings`:** Click the gear icon (**`Display settings`**) in the page header to toggle individual chart panels on or off. Panel visibility is saved per browser.
- **Export Stats CSV:** Downloads a key-value CSV containing summary fields, file-size percentiles, quality flag counts, score coverage, mean scores, and every histogram distribution. Histogram exports always use default bucket edges rather than custom edits.
- **Export Tags CSV:** Downloads a `tag,count` CSV of up to 500 tag frequencies computed from your captions (disabled when no tags exist).
