# Feature Reference

An index of Crucible's documentation. Each topic below has its own page.

## By workflow

The order images travel through the app:

| Step | Topic | |
|---|---|---|
| 1 | Create datasets and group them into categories; upload, import or rescan images into them | [Datasets](datasets.md) |
| 1 | Browse, filter, select and sort a dataset's images; add images from the gallery's **Add images** menu; act on a selection from a bar you can customize; reorder by hand | [Gallery](gallery.md) |
| 1 | File images into subfolders; rename and re-nest them | [Subfolders](subfolders.md) |
| 1 | Generate images with your own ComfyUI workflow | [ComfyUI Generation](comfyui.md) |
| 1 | Fill a ComfyUI queue: paste, import or generate prompts, file each row in a folder, reuse prompts from a shared library, duplicate plans and copy rows between them, by menu or drag and drop | [ComfyUI Queue](comfy-queue.md) |
| 1 | Describe a whole foldered dataset once and expand it into a ComfyUI queue | [ComfyUI Blueprints](comfy-structured.md) |
| 1–7 | Run a plan end to end in one press: fill, generate, score, caption, export, repeating until every folder holds enough images that pass a quality gate; check it first with a dry run, and keep its settings as shareable recipes | [Automated Runs](runs.md) · [Setting up a run](run-setup.md) · [Repeating a run](repeating-runs.md) |
| 1 | Hold videos as sources for frame extraction | [Videos](video.md) |
| 1 | Extract frames from videos, shot by shot | [Frame Extraction](video-extraction.md) |
| 2 | Caption with local ML models or any OpenAI-compatible API, from the Captioning page's Write mode | [AI Captioning](captioning.md) |
| 2 | Caption by hand with help: other images' captions, a Danbooru tag check and synonym suggestions | [Image Detail](image-detail.md) |
| 2 | Pick a captioning model, and what to do when images come back uncaptioned | [Caption Models](caption-models.md) |
| 2 | Mark images with a shared vocabulary of labels — a second axis alongside subfolders | [Labels](labels.md) |
| 3 | Score for aesthetics, technical quality, watermarks and NSFW | [Quality Scoring](scoring.md) |
| 3 | Compare images against reference images for style, read as a percentile | [Style Similarity](style-similarity.md) |
| 3 | Review and clear the duplicate groups a scoring run found | [Duplicate Resolution](duplicates.md) |
| 3 | Check a dataset's health: what is wrong with it, which images, and the page that fixes it; keep notes on the dataset; ask an AI analyst about it | [Dataset Analyst](analyst.md) |
| 3 | Check each caption against its image with a vision model, from the Captioning page's Check mode, a gallery selection or the image's own page | [Checking captions](analyst.md#checking-captions-against-images) |
| 3 | Find the images that show something you describe, asked of a vision model from the gallery's Look for… button, a trial first; open the matches as a filter or label them | [Look for](look-for.md) |
| 3 | See what a dataset is made of: its images grouped by what they show, automatically or into groups you define with phrases and example images, filtered in the gallery or shown as a balance overview on the Health page | [Content groups](content-groups.md) |
| 3 | Compare images side by side with linked zoom, to pick a keeper or judge an edit; export a contact sheet | [Compare](compare.md) |
| 4 | Detect and segment objects; crop to subject; locate watermarks | [Object Detection](detection.md) |
| 5 | Batch-edit captions, crops, resizes; upscale, LUT color grade and remove watermarks; regenerate thumbnails | [Batch Editing & Image Processing](editing.md) |
| 5 | Re-cut curated video frames from their source at full resolution | [Re-extracting Frames](video-reextract.md) |
| 5 | Merge synonymous and redundant tags across a dataset | [Tag Consolidation](tag-consolidation.md) |
| 6 | Snapshot, branch, diff, and restore dataset state | [Dataset Versioning](versioning.md) |
| 7 | Output to Kohya, AI Toolkit, or a plain folder — with loss masks | [Export](export.md) |

## By page

| Sidebar item | Documented in |
|---|---|
| Datasets | [datasets.md](datasets.md) |
| Gallery, image detail, Compare | [gallery.md](gallery.md) · [image-detail.md](image-detail.md) · [subfolders.md](subfolders.md) · [compare.md](compare.md) |
| Videos strip, video detail | [video.md](video.md) · [video-extraction.md](video-extraction.md) · [video-reextract.md](video-reextract.md) |
| Captioning | [captioning.md](captioning.md) · [caption-models.md](caption-models.md) · [analyst.md](analyst.md#checking-captions-against-images) |
| Score images | [scoring.md](scoring.md) · [reading-scores.md](reading-scores.md) · [style-similarity.md](style-similarity.md) · [duplicates.md](duplicates.md) |
| Stats | [statistics.md](statistics.md) |
| Health | [analyst.md](analyst.md) |
| Analyst | [analyst-chat.md](analyst-chat.md) · [analyst-context.md](analyst-context.md) · [analyst-suggestions.md](analyst-suggestions.md) |
| Bulk Edit | [editing.md](editing.md) · [detection.md](detection.md) |
| Consolidate Tags | [tag-consolidation.md](tag-consolidation.md) |
| Versions | [versioning.md](versioning.md) |
| ComfyUI | [comfyui.md](comfyui.md) · [comfy-queue.md](comfy-queue.md) · [comfy-structured.md](comfy-structured.md) |
| Runs | [runs.md](runs.md) · [run-setup.md](run-setup.md) · [repeating-runs.md](repeating-runs.md) |
| Export | [export.md](export.md) |
| Booru Browser | [workspace.md](workspace.md#booru-tag-lookup) |
| File Browser | [file-browser.md](file-browser.md) |
| Logs | [workspace.md](workspace.md#logs) |
| Settings | [settings.md](settings.md) · [llm-providers.md](llm-providers.md) · [labels.md](labels.md) |

## Everything else

| Topic | |
|---|---|
| Source & license provenance — where images came from, how licenses are inherited and captured | [provenance.md](provenance.md) |
| Licenses and credits — the license list, commercial-use and attribution rules, and the `CREDITS.md` / `licenses.csv` an export writes | [licenses.md](licenses.md) |
| Statistics dashboard — histograms, tag frequency, detection audit, CSV export | [statistics.md](statistics.md) |
| Settings reference — all ten tabs, the light and dark themes among them | [settings.md](settings.md) · [llm-providers.md](llm-providers.md) · [labels.md](labels.md) |
| Background jobs, hardware meters, split view, dialog keyboard behavior, logs, booru lookup | [workspace.md](workspace.md) |
| Starting the server, restart & shutdown, database backups | [server.md](server.md) |

All long-running operations run in a background job queue and stream real-time progress to the UI — see [Background jobs](workspace.md#background-jobs--the-top-bar).
