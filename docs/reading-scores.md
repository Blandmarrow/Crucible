# Reading your scores

Understand what your scoring numbers mean once a run finishes: how quality flags work, when scores go stale, and why the two aesthetic models use separate scales. Starting a scoring run and what each scorer measures are covered in [Quality Scoring](scoring.md).

Available from: the **Score images** page, the gallery's flag filters and thumbnail badges, the image detail page's flag row, and the [Export](export.md) preview.

## Quality flags

Crucible sets quality flags automatically when a score crosses its threshold, or when a captioning or pipeline check triggers it:

| Flag | Default threshold or trigger |
|---|---|
| **Blurry** | `Laplacian variance` (an edge-sharpness measure) < 100 |
| **Noisy** | Smooth-region noise standard deviation > 15 |
| **Near-uniform** | Grayscale standard deviation < 12 (mostly flat or single-color image) |
| **Watermark** | CLIP watermark score ≥ 0.6 |
| **Duplicate** | Perceptual hash (`pHash`) Hamming distance (how many fingerprint bits differ) < 8 vs. another image |
| **NSFW** | Marqo NSFW classifier score ≥ 0.5 |
| **AI artifacts** | No threshold — set by captioning when a caption contains thinking blocks or hedging language ([Captioning](captioning.md#the-ai-artifacts-flag)) |
| **Negative phrasing** | No threshold — set automatically on prose captions containing visual-absence statements; tag-style captions are skipped ([Captioning](captioning.md#the-negative-phrasing-flag)) |
| **Gate-rejected** | No threshold — set by an automated run's quality gate on images that fail its bar ([Automated Runs](runs.md#the-gate)) |

The first six thresholds are configurable in **Settings → Quality Thresholds** ([Settings](settings.md)). Crucible never changes existing flags on its own when you edit a threshold. For blur, noise, uniformity, watermark, and NSFW, the [Health](analyst.md) page warns when stored flags were made with an earlier threshold and offers **Re-flag from stored scores…** so you can update one dataset immediately without re-running models (after reviewing the before/after counts, with an optional snapshot toggle). Images with stale scores are skipped so you can re-score them instead, and **Duplicate** groups still update only when you run **Technical · OpenCV** scoring.

**Gate-rejected** images are excluded from exports by default, and their failure reasons are saved beside the flag. Moving an image out of the `rejects` folder—or copying it to another dataset, or renaming or deleting that folder—clears the flag so the image counts again.

The **Watermark** flag only indicates *that* an image likely contains a watermark, not where it sits. To detect its bounding box or mask, see [Locating watermarks](detection.md#locating-watermarks).

## Stale scores

Editing an image **in place**—resizing, cropping, upscaling, applying a LUT grade, cropping to a detected subject, removing a watermark, or re-extracting a video frame at full resolution—replaces its pixels without re-running scoring. Existing numbers then describe an image that no longer exists. Blur is affected most because it depends on resolution: a score from a 1024 px preview frame says little about the 4K frame that replaced it.

Crucible marks only images that already have scores. Editing an unscored upload leaves it clean, since there are no scores to invalidate. (Images marked by an older version of Crucible keep their mark until you score or edit them again.)

Stale scores appear in three places:

- An amber clock badge on the gallery thumbnail.
- A **Scores stale** chip in the flag row on the image detail page.
- A warning in the [Export](export.md) preview showing how many images are stale and how many of them pass your current export filters.

This warning matters most when **Exclude flagged** is turned on at export: stale flags can drop images you fixed or ship ones you meant to exclude.

**To clear a stale mark, run scoring again** with the same scorers that produced the image's scores. The mark clears only once every quality score the image carries has been refreshed. A watermark-only pass will not clear an image that also holds a blur score, and an embeddings-only pass writes no quality scores so it never clears stale flags. Style similarity is tracked separately and neither clears nor blocks clearing.

**Embeddings are deleted, not marked.** In-place edits—and restoring a [snapshot](versioning.md) that puts older pixels back—immediately delete an image's CLIP and DINOv2 embeddings, whether or not it has quality scores. [Style Similarity](style-similarity.md) skips edited images until they are re-embedded. To rebuild missing embeddings, click **Score what's missing** with **Style embeddings · CLIP** and **DINOv2 embeddings** checked (plus **DINOv2 per-layer embeds** if you use numbered layers or all-layers mode).

## Choosing the aesthetic model

Checking **Aesthetic score** reveals the **Aesthetic model** picker below the scorer grid:

| Model | What it is |
|---|---|
| **`LAION (CLIP ViT-L/14)`** | LAION's aesthetic head over a CLIP vision backbone (a neural network that turns images into visual features). Shares its 2.1 GB model with Watermark detection and CLIP style embeddings, so checking those alongside costs no extra VRAM. |
| **`Aesthetic Predictor V2.5 (SigLIP)`** | A newer predictor over a SigLIP-so400m vision backbone (2.0 GB, loaded separately). Rates photographs and illustrations more evenly than LAION. |

Your model choice is per run and remembered across datasets and restarts. Click **Reset to defaults** in the panel header to switch back to **`LAION (CLIP ViT-L/14)`**.

**The two scales are not comparable.** Both output a number from 1 to 10, but a 6.2 from LAION does not mean the same thing as a 6.2 from V2.5. Crucible records which model scored each image and shows the split under the picker—for example: *"Aesthetic coverage: 1,970 scored — 1,204 by LAION (CLIP ViT-L/14), 766 by Aesthetic Predictor V2.5 (SigLIP)"*.

When some images were scored by a different model than the one selected, a **Re-score N with …** button appears beside the coverage line. It updates only those images to the selected model and leaves unscored images alone; use **Run scoring** or **Score what's missing** for unscored images.

Mixing both models in one dataset weakens features that rank or filter on a single score:

- **[Duplicate resolution](duplicates.md)** disables **Keep best** on any group containing scores from two models and names both models in the tooltip. Bulk **Keep best** skips mixed groups and reports how many were skipped. **Keep first** does not read scores and still works.
- **[Export](export.md)** warns you about the split in the preview, and notes if a minimum aesthetic filter is being applied across both scales at once.
- **Stats** displays the per-model breakdown under the Aesthetic bar in **Score coverage**, though the aesthetic histogram itself combines all scores into one chart.

## After the CLIP fix (November 2026)

Until November 2026, Crucible loaded CLIP with the wrong layer activation function. Because CLIP powers the LAION aesthetic score, watermark detection, and CLIP style embeddings, all three were slightly skewed (on a test library, 8% of watermark flags flipped and LAION scores shifted by up to a point). Updating to the fixed build runs a one-time startup migration:

- **CLIP style embeddings are removed.** Regenerate them using **Score what's missing** with **Style embeddings · CLIP** checked before running **CLIP** or **CLIP + DINOv2** style similarity.
- **Watermark scores and Watermark flags from scoring are removed.** Re-run them using **Score what's missing** with **Watermark detection** checked. Flags set by a [detection scan](detection.md#locating-watermarks) are kept.
- **Old LAION scores are kept but relabeled `"LAION (old build — re-score)"`.** Pick **`LAION (CLIP ViT-L/14)`** and click **Re-score N with LAION (CLIP ViT-L/14)** to update them. Note that this button re-scores *every* image scored by a different model, so in a mixed dataset it also re-scores V2.5 images with LAION.

The same migration updates your saved [versions](versioning.md) so restoring an older snapshot cannot reintroduce broken scores. Crucible backs up the database to `backups/` first and logs how many records changed at startup.
