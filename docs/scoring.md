# Quality Scoring

Score every image across aesthetic, technical, watermark, and NSFW metrics, and generate the visual embeddings that [Style Similarity](style-similarity.md) compares. Then filter and curate your dataset using the results.

Available from: the **Score images** sidebar item on any dataset page, and the **Score** button in the gallery selection toolbar (which scores only the selected images). Click **`? Guide`** in the header for a quick overview of the page.

## Running a scoring run

Check the scorers you want and click **Run scoring**. All checked scorers run together in one background job, so measuring several metrics at once takes a single pass over the dataset.

| Scorer | What it does | Cost |
|---|---|---|
| **Aesthetic score** | Rates visual appeal on a 1–10 scale. Pick **`LAION (CLIP ViT-L/14)`** or **`Aesthetic Predictor V2.5 (SigLIP)`** — see [Choosing the aesthetic model](reading-scores.md#choosing-the-aesthetic-model). | GPU · 2.0–2.1 GB |
| **Technical · OpenCV** | Measures blur, noise, flat (near-uniform) images, color, saturation, brightness, and near-duplicates. | CPU only |
| **Watermark detection** | Flags text overlays and logos using CLIP. | GPU · 2.1 GB |
| **Style embeddings · CLIP** | Generates CLIP embeddings required for CLIP or blended [style similarity](style-similarity.md). | GPU · 2.1 GB |
| **DINOv2 embeddings** | Generates object-aware embeddings for DINOv2 or blended style similarity. | GPU · 1.2 GB |
| **DINOv2 per-layer embeds** | Stores all 12 layer vectors so you can choose a specific layer for style matching (shown only when **DINOv2 embeddings** is checked). | GPU · 1.2 GB |
| **NSFW detection · Marqo** | Flags explicit images using the Marqo NSFW classifier. | GPU · 1.0 GB |

CLIP-based VRAM costs do not stack. **Watermark detection**, **Style embeddings · CLIP**, and **`LAION (CLIP ViT-L/14)`** share one CLIP ViT-L/14 model, so checking all three uses 2.1 GB once. Choosing **`Aesthetic Predictor V2.5 (SigLIP)`** loads its own SigLIP model (~2.0 GB) on top of CLIP when Watermark or CLIP embeddings are also checked. **DINOv2** and **NSFW** are separate models and add to the total.

If your dataset has subfolders, use the subfolder dropdown in the panel header to score one folder at a time. You can also enter an optional **job label** to identify the run in the job queue and in [Logs](workspace.md#logs).

## Stopping and finishing a run

A scoring run saves results in chunks of about 1,000 images, one scorer after another. If you cancel a run, restart the app, or lose power partway through, completed chunks keep their scores and only the chunk in progress is lost.

To finish an incomplete run, check the same scorers and click **Score what's missing** beside **Run scoring**. Each scorer runs only on images that lack its result, images marked stale (see [Stale scores](reading-scores.md#stale-scores)), and images that previously failed to decode. Already-scored images are skipped; if nothing is left, Crucible tells you and starts no job.

You can also resume a stopped run from [Logs](workspace.md#logs) using its **Retry** button. **Retry** behaves like **Score what's missing** using the original scorers and scope, so you do not need to re-check them. Because it skips images that already have results, use **Run scoring** instead when replacing existing scores. To resume a stopped **Re-score N with …** run, click that button again—it automatically skips images already moved to the new model.

The progress bar tracks the whole run across all checked scorers. The text beneath it shows the image count and step number for the scorer running now.

### VRAM after a run

- **Automatic unload (default):** When a run finishes, cancels, or fails, Crucible unloads the scoring models it loaded and frees their VRAM. Captioning or detection models loaded for other work stay loaded.
- **Keep models warm:** Turn off **Settings → Quality Thresholds → Unload scoring models when a run finishes** if you score repeatedly and want to skip reloading models each time.
- **Manual unload:** Whenever scoring models remain loaded—with auto-unload off, after uploading external reference images for style similarity, or after a canceled run—an **Unload models · N GB** button appears in the panel header. It shows how much VRAM it will free and disappears once cleared.
- **Active-job safety:** The unload button is disabled while a scoring run is active, and rejects requests from another pane or tab with *A scoring run is in progress* so it cannot interrupt a live job. If another feature is using a scoring model, Crucible leaves that model loaded, frees the rest, and notifies you.

Embeddings are inputs for comparison, not scores themselves. Run **Style embeddings · CLIP** or **DINOv2 embeddings** first so [Style Similarity](style-similarity.md) has vectors to compare afterward.

## What each scorer produces

| Scorer | Metrics |
|---|---|
| **Technical · OpenCV** | Blur (`Laplacian variance`, a sharpness measure based on edge contrast), noise (pixel variation in smooth regions), uniformity (grayscale standard deviation), color richness, saturation, brightness (mean grayscale, 0–1), plus duplicate grouping |
| **Aesthetic score** | Aesthetic score (1–10) and which model produced it |
| **Watermark detection** | Watermark score (0–1, CLIP zero-shot) and the **Watermark** flag |
| **Style embeddings · CLIP** | 768-number CLIP ViT-L/14 embedding (a numeric summary of visual features) per image |
| **DINOv2 embeddings** | 768-number final embedding, plus vectors from all 12 transformer layers when **DINOv2 per-layer embeds** is checked |
| **NSFW detection · Marqo** | NSFW score (0–1, Marqo `nsfw-image-detection-384` classifier) and the **NSFW** flag |

A few details to keep in mind when reviewing results:

- **Unreadable files:** Corrupt, truncated, or unsupported image files record no scores rather than zeros across Technical, Aesthetic, Watermark, and NSFW. They stay unscored instead of skewing averages or coverage.
- **Newer technical metrics:** Datasets scored before a metric existed (such as brightness) keep all older scores but have no data for the new metric. **Stats** notes that a Technical re-run is needed rather than showing an empty chart, even if overall coverage looks complete.
- **Older photo datasets and EXIF rotation:** GPU runs before 2026-07-30 read stored pixels without applying camera EXIF rotation tags, while Technical scoring applied them. Generated PNG and WebP images carry no rotation tag and are unaffected. If you have an older photo dataset, re-run the GPU scorers—especially embeddings used for style similarity.

Duplicate detection has no separate checkbox. Crucible computes each image's `perceptual hash (pHash)`—a compact visual fingerprint that stays similar across resizes and recompression—at import time. Checking **Technical · OpenCV** runs the grouping pass that compares those hashes, sets the **Duplicate** flag, and clears stale duplicate marks. Review and clear duplicate groups on [Duplicate Resolution](duplicates.md).

See [Reading your scores](reading-scores.md) for quality flag thresholds, stale score rules, and choosing an aesthetic model.
