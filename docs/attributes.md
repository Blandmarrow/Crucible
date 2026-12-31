# Dataset Attributes and Quota Solver

Define structured, dataset-scoped enum axes (such as `subject_type` or `camera_angle`), inspect 2D coverage across pairs of axes, run calibrated vision batch tagging, and solve balanced, deduplicated quota sets.

Available from: the **Attributes** tab on the [Health](analyst.md) page. For browsing and filtering by attributes, see [Gallery](gallery.md); for per-image inspection and verification, see [Image Detail](image-detail.md); for filtered exports, see [Export](export.md); for running quota solves or multi-step tagging plans from chat, see [Analyst Tools](analyst-tools.md) and [Plan-and-Run Auto Mode](analyst-plan-and-run.md).

## Structured axes

Switch to the **Attributes** tab on **Health** to manage axes inside three collapsible, scrollable panels:

- **Search, filter, and layout**: Search axes by name, key, values, or rubric, filter with **All axes**, **Single-value**, **Multi-value**, or **Has stale**, switch between **Cards** and **Compact table**, or click **Ask Analyst** to open the analyst chat beside Health.
- **Re-tagging stale images per axis**: Clicking any axis's stale count opens the batch tagger pre-scoped to stale images on that axis (click **Clear scope** inside the modal if you want to widen the run back to the full dataset).
- **Where attributes appear across Crucible**: Once a dataset defines at least one axis (all attribute UI stays hidden on 0-axis datasets unless noted), [Image Detail](image-detail.md) shows the **Attributes** panel, [Gallery](gallery.md#filtering-and-pinning) adds the **Attributes** filter popover, removable attribute chips, an amber **Stale (N)** toggle chip (which stays visible at `Stale (0)` while active so you can toggle it off directly), and optional 1-line card tags, [Export](export.md#filtering-images) adds inline attribute filtering, and the Gallery selection bar's **Attributes** button activates (disabled when the dataset has no axes or when the selection spans multiple datasets).

## 2D cross-axis coverage matrix and quota solver

- **Coverage matrix**: Inspect any two axes in a sticky-header matrix with **Swap**, **Quota target shading**, and **Shortfalls only** filters; click any cell to open those images in the Gallery.
- **Quota solver**: Click **Quota Solver** (or ask [Analyst Chat](analyst-tools.md)) to build a balanced, deduplicated, visually diverse fixed image set with ranked runner-ups. Stale tags still count with a warning, and cap-blocked shortfalls are called out. Use the Gallery's **Set Scope Popover** for **Save as Label**, **Export this Set**, or switching **Keep / Runner-ups** ([Gallery](gallery.md#filtering-and-pinning)).

## Batch tagging and calibration history

- **Eligible providers**: Click **Batch Tag** to tag across axes with any LLM provider that has **Allow sending images to this provider** enabled—choosing either a model that already passed **Check vision** or the provider's unchecked **default model** (labeled `(will check vision on start)`, which Crucible checks automatically when tagging starts; failed or 256 px-capped models stay blocked). If the automatic first-use check fails or cannot finish, the run pauses cleanly so you can fix the provider or model and click **Resume**. Settings → [LLM Providers](llm-providers.md#llm-providers) displays measured vision regimes and auto-batching recommendations.
- **Batch mode & resolution override**: **Batch Tag** displays the exact pixel size sent per mode (`1×1`, `4×1`, `2×2`, `3×3`) and lets you enter an optional custom resolution override (clamped to the provider's **Max image size**).
- **Run history**: Active, calibration-ready, and paused runs stay pinned at the top; the five newest completed runs always show, while older finished runs fold behind **Show all**.
- **Calibration workflow**: Run a 30-image **Calibration** sample first, correct mistakes in the disagreement matrix, adjust rubrics if needed, and click **Promote to full** (both **Promote to full** and **Resume** preview remaining estimates and per-run token caps).
- **Staleness and re-runs**: Editing image pixels marks both manual and AI attributes stale, and editing an axis rubric marks affected AI attributes stale, so re-runs only tag missing or stale axes (you can also verify unchanged values manually on [Image Detail](image-detail.md#image-tools-and-panels)).
