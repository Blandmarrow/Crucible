# Feature Reference

An index of Crucible's documentation. Each topic below has its own page.

## By workflow

The order images travel through the app:

| Step | Topic | |
|---|---|---|
| 1 | Create datasets, follow the **Getting started** checklist, organize categories, and import or rescan images | [Datasets](datasets.md) |
| 1 | Generate images with your own ComfyUI workflow | [ComfyUI Generation](comfyui.md) |
| 1 | Build and manage ComfyUI prompt queues, shared prompt libraries, and plans | [ComfyUI Queue](comfy-queue.md) |
| 1 | Describe a foldered dataset once and expand it into a ComfyUI queue | [ComfyUI Blueprints](comfy-structured.md) |
| 1 | Store videos as sources for frame extraction | [Videos](video.md) |
| 1 | Extract frames from videos, shot by shot | [Frame Extraction](video-extraction.md) |
| 1–7 | Automate fill, generate, score, caption, and export in repeating runs with recipes | [Automated Runs](runs.md) · [Setting up a run](run-setup.md) · [Repeating a run](repeating-runs.md) |
| 2 | Browse, filter, select, sort, and manually reorder images; customize the selection bar | [Gallery](gallery.md) |
| 2 | File images into logical subfolders; rename and re-nest them | [Subfolders](subfolders.md) |
| 2 | Tag images across subfolders with a shared label vocabulary | [Labels](labels.md) |
| 3 | Score aesthetic quality, technical sharpness, watermarks, NSFW, and duplicates | [Quality Scoring](scoring.md) |
| 3 | Compare images against style reference images, read as a percentile | [Style Similarity](style-similarity.md) |
| 3 | Review and resolve duplicate groups found during scoring | [Duplicate Resolution](duplicates.md) |
| 3 | Run automated dataset Health checks, keep Notes and attached reference docs, and ask the AI analyst | [Dataset Analyst](analyst.md) |
| 3 | Define dataset attributes, run calibrated vision batch tagging, and solve balanced quota sets | [Dataset Attributes & Quota Solver](attributes.md) |
| 3 | Draft and run validated multi-step curation plans with calibration, visual audits, and fixed image sets | [Plan-and-Run Auto Mode](analyst-plan-and-run.md) |
| 3 | Ask a vision model to find images matching a description | [Look for](look-for.md) |
| 3 | Group images by visual content to inspect dataset balance | [Content groups](content-groups.md) |
| 3 | Compare images side by side with linked zoom and export contact sheets | [Compare](compare.md) |
| 4 | Batch-caption images with local models or an API in **Write captions** | [AI Captioning](captioning.md) |
| 4 | Choose a captioning model and handle uncaptioned results | [Caption Models](caption-models.md) |
| 4 | Verify captions against images with a vision model in **Check captions** | [Checking captions](caption-check.md) |
| 4 | Inspect one image, edit captions with Danbooru and synonym helpers, and apply quick tools | [Image Detail](image-detail.md) |
| 5 | Detect and segment objects, crop to subject, and locate watermarks | [Object Detection](detection.md) |
| 5 | Batch-edit captions, crop, resize, upscale, LUT grade, remove watermarks, and rebuild thumbnails | [Batch Editing & Image Processing](editing.md) |
| 5 | Re-extract curated video frames from their source at full resolution | [Re-extracting Frames](video-reextract.md) |
| 5 | Merge duplicate and synonymous tags across a dataset | [Tag Consolidation](tag-consolidation.md) |
| 6 | Create snapshots and branches, compare versions, and restore earlier states | [Dataset Versioning](versioning.md) |
| 7 | Export filtered images, captions, and loss masks for Kohya, AI Toolkit, or plain folders | [Export](export.md) |
| 8 | Import external LoRA training runs, track live progress/Sync, compare loss curves, CLIP/aesthetic trajectories, and checkpoint samples, and check for potential CLIP memorization | [Training](training.md) · [Inspection & Analysis](training-inspection.md) · [Samples, CLIP Check & Analyst](training-samples-clip.md) |

## By page

| Sidebar item | Documented in |
|---|---|
| Datasets | [datasets.md](datasets.md) |
| Gallery, Image Detail, Compare | [gallery.md](gallery.md) · [image-detail.md](image-detail.md) · [subfolders.md](subfolders.md) · [compare.md](compare.md) |
| Videos strip, video detail | [video.md](video.md) · [video-extraction.md](video-extraction.md) · [video-reextract.md](video-reextract.md) |
| Captioning | [captioning.md](captioning.md) · [caption-models.md](caption-models.md) · [caption-check.md](caption-check.md) |
| Score images | [scoring.md](scoring.md) · [reading-scores.md](reading-scores.md) · [style-similarity.md](style-similarity.md) · [duplicates.md](duplicates.md) |
| Stats | [statistics.md](statistics.md) |
| Health | [analyst.md](analyst.md) · [attributes.md](attributes.md) · [content-groups.md](content-groups.md) |
| Analyst | [analyst-chat.md](analyst-chat.md) · [analyst-context.md](analyst-context.md) · [analyst-tools.md](analyst-tools.md) · [analyst-suggestions.md](analyst-suggestions.md) · [analyst-actions.md](analyst-actions.md) · [analyst-plan-and-run.md](analyst-plan-and-run.md) |
| Bulk Edit | [editing.md](editing.md) · [detection.md](detection.md) |
| Consolidate Tags | [tag-consolidation.md](tag-consolidation.md) |
| Versions | [versioning.md](versioning.md) |
| ComfyUI | [comfyui.md](comfyui.md) · [comfy-queue.md](comfy-queue.md) · [comfy-structured.md](comfy-structured.md) |
| Runs | [runs.md](runs.md) · [run-setup.md](run-setup.md) · [repeating-runs.md](repeating-runs.md) |
| Export | [export.md](export.md) |
| Training | [training.md](training.md) · [training-inspection.md](training-inspection.md) · [training-samples-clip.md](training-samples-clip.md) |
| Booru Browser | [workspace.md](workspace.md#booru-tag-lookup) |
| File Browser | [file-browser.md](file-browser.md) |
| Logs | [workspace.md](workspace.md#logs) |
| Settings | [settings.md](settings.md) · [llm-providers.md](llm-providers.md) · [labels.md](labels.md) |

## Everything else

| Topic | |
|---|---|
| Source & license provenance — tracking origins, inheritance, and import capture | [provenance.md](provenance.md) |
| Licenses and credits — license list, commercial rules, and `CREDITS.md` / `licenses.csv` | [licenses.md](licenses.md) |
| Stats dashboard — histograms, tag frequency, detection audit, and CSV export | [statistics.md](statistics.md) |
| Settings reference — all ten tabs, including themes, thresholds, and providers | [settings.md](settings.md) · [llm-providers.md](llm-providers.md) · [labels.md](labels.md) |
| Workspace — `? Guide` popovers, inline `?` tips, jobs, meters, split view, logs, and booru lookup | [workspace.md](workspace.md) |
| Keyboard shortcuts — `?` cheat sheet, `g` page chords, gallery & file browser keys, split-pane switching | [keyboard-shortcuts.md](keyboard-shortcuts.md) |
| Server — starting, restarting, shutting down, and database backups | [server.md](server.md) |

All long-running operations run in a background job queue and stream real-time progress to the UI — see [Background jobs](workspace.md#background-jobs--the-top-bar).
