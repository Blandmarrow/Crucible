# Training

Track external LoRA training runs directly alongside the datasets that produced them: import checkpoint samples and loss logs, sync in-progress runs, check for training-data memorization with CLIP, and compare iterations with the Dataset Analyst.

Available from: **Training** under **Ship & Iterate** in the dataset sidebar (`/datasets/:id/training`). Click **`? Guide`** in the header for a quick overview, or open **Training** beside **Gallery** or **Analyst** in [Split View](workspace.md#split-view).

## The LoRA iteration loop

Crucible does not lock you into a single trainer or run training jobs itself. Instead, the **Training** page closes the feedback loop around whatever external trainer you already use:

1. **[Export](export.md)** a curated dataset (or fixed quota set) — Crucible records the export and writes a `.crucible-export.json` sidecar receipt.
2. **Train externally** in AI-Toolkit, Kohya (`sd-scripts`), SimpleTuner, OneTrainer, or any other trainer.
3. **Import or Sync** the output folder on **Training** to copy checkpoint sample images, parse hyperparameters and loss logs, and link back to the export and [snapshot](versioning.md).
4. **Check memorization** with CLIP nearest-neighbor matching to spot samples that closely replicate specific training images.
5. **Ask Analyst** to compare runs, inspect checkpoint samples, and diagnose overfitting, caption drift, or dataset gaps.
6. **Iterate to v2** — refine captions or balance on a new snapshot, export again, import the next run linked to its parent run, and compare `Run A vs Run B`.

When a dataset has no saved runs yet, the Training page shows an empty state with shortcuts to **+ Import Run**, **+ Notes-Only Run**, and **Go to Export**.

## Adding a training run

Click **`+ Import Run`** in the header to open the preview-first import dialog. Crucible reads your trainer folder strictly **read-only** — it never writes to or modifies your trainer directory, and no sample images are copied until you review the preview and confirm.

Three import modes are available:

### AI-Toolkit

Point **Output folder** at an AI-Toolkit run directory:

- **Automatic config & loss parsing** — Reads `config.yaml` (falling back to `.job_config.json`) up to 512 KB, extracts normalized hyperparameters (scrubbing host paths and secret keys), and reads native `loss_log.db` automatically when present.
- **Automatic export provenance** — Probes the dataset folder referenced in the trainer config for `.crucible-export.json` (inside the folder, in a single Kohya `N_name` concept subfolder, or in its parent directory for Plain exports) and verifies it against your live database. Matching exports auto-fill the linked **Export** and **Snapshot** (with a **clean** or amber **dirty** badge when the dataset had un-snapshotted edits at export time). Picking an export manually also selects its snapshot. You can clear either link to **None** before importing; switching to a different snapshot clears a conflicting export, and stale, conflicting, or newer re-exported sidecars warn you and skip auto-linking.
- **Checkpoints & samples** — Matches sample images in `samples/` and `.safetensors` checkpoints in the run root, keeping each sample's prompt text and seed.
- **Preview & selective import** — Review parsed hyperparameters, any warnings in the **import-warnings banner**, and discovered checkpoints; set **Run name**, **Parent run**, and **Initial notes**, and use **All** / **None** or individual checkboxes to skip steps before copying samples. Steps unchecked at import stay skipped on later Syncs and cannot be re-added from the UI.

### Generic Folder

Use **Generic Folder** for Kohya (`sd-scripts`), SimpleTuner, OneTrainer, or any custom folder of preview images:

- **Folder & sample subfolder** — Pick the run's root folder and optionally specify a relative **Sample subfolder** (for example, `sample` or `previews`).
- **Live step-regex tester** — Built-in step patterns cover `step_1000`, `__000001000_`, Kohya step-numbered names (skipping `_e000001_` per-epoch files), and OneTrainer `training-sample-N-...` names. Enter a custom regular expression (including Python `(?P<step>...)` named groups) to test against example names before **Preview**, and against discovered filenames (including unmatched files) after **Preview**.
- **Optional config & export auto-linking** — Attach an optional `.yaml`, `.yml`, or `.json` config file to extract normalized hyperparameters (host paths and secret keys stripped). When the config sets `train_data_dir`, `dataset_dir`, `data_dir`, or `folder_path`, Crucible probes for `.crucible-export.json` (including a single `N_name` Kohya concept subfolder under `train_data_dir`) and auto-fills **Export** and **Snapshot** unless the export is stale or newer than the run.
- **CSV loss log** — Provide a CSV file path or paste CSV text (up to 20 MB). Headers match case-insensitively and require a step column (`step` or `global_step`) plus a primary loss column (`loss`, `loss/loss`, or `train_loss`), with optional `lr` / `learning_rate`, `epoch`, timestamp/elapsed columns (`wall_time`, `timestamp`, `time`, `elapsed_sec`, `elapsed`), `val_loss` / `val/loss`, and auxiliary metrics (`loss_*`, `ema_loss*`, `grad_norm*`, `grad_*`, `timestep/*`, `t_bucket_*`). Non-finite (`NaN`/`inf`) or exact `0.0` losses trigger warnings in the preview.
- **Preview, lineage & selective checkpoints** — Set **Run name**, linked **Export** (auto-selecting its **Snapshot**), optional **Parent run** (`v1 → v2`), and **Initial notes**, review warnings and discovered steps, and pick checkpoints with **All** / **None** or checkboxes. Generic Folder samples carry no prompt or seed metadata, so **Compare A vs B** pairs them by position.

### Notes-Only Run

Create a **Notes-Only Run** when you want to log a training experiment without a local output folder (for example, a remote cloud run or a baseline record). Only a **Name** is required; you can also set base model, architecture, parent run lineage, snapshot/export links, and notes. Notes-only runs start with the **Notes only** status (changeable later via **Edit**). Because there is no source folder on disk, **Sync** is unavailable on notes-only runs.

## Managing runs

The collapsible **Training Runs** panel lists your runs newest-first and scales to large iteration histories:

- **Cards and Compact table** — Toggle between **Cards** (rich overview with hyperparameter chips, lineage, attribute mix, and loss sparkline) and **Compact table** for denser scanning.
- **Progress, pace & ETA** — Runs with a configured target step count or logged timestamps show a 4px progress bar (`current / target` steps), step pace (`s/it`), and pause-clamped elapsed time on **Cards** and in the **Progress** column of **Compact table**. Estimated time remaining (**ETA**) is shown only while a run's status is **Running**, never on stopped or completed runs.
- **Best checkpoint jump** — Once you tag one or more checkpoints as **Sweet spot**, a clickable **`★ Best: @step`** pill (with **`+N`** when multiple sweet spots exist) appears on the run card and table row; clicking it jumps **Compare A vs B** directly to the earliest sweet-spot step.
- **Filters** — Narrow runs by search text, **Base model** (listing the architecture when known, or base model name), and **Status** (`Running`, `Completed`, `Stopped`, `Failed`, `Notes only`, plus **Memorized** and **Needs CLIP check**).
- **Lineage & provenance** — Each run displays its parent run (`v1 → v2`), linked export and snapshot (with an amber **dirty** badge when the dataset had un-snapshotted edits at export time), normalized hyperparameter chips, and a frozen **Attribute Mix** bar captured at import time. On datasets without [attribute axes](attributes.md), the Attribute Mix bar stays completely hidden.
- **Inline notes & Edit** — In **Cards** view, edit multi-line **Run notes** directly inline (`Enter` saves, `Shift+Enter` adds a new line); in either view, click **Edit** to update the run's name, status, base model / architecture, parent run, or snapshot/export links (picking an export selects its snapshot). Updating links later does not rewrite the frozen dataset summary captured when the run was imported.
- **Raw Config (local-only privacy)** — Every imported run includes a **Raw Config** button (**Config** in the table view) opening a dialog badged **Local UI only — never sent to Analyst** (when no config file was captured, the dialog notes `"No raw configuration file was captured for this run."`). Raw configs stay strictly local and never leave your machine through Analyst Chat.
- **Delete** — Removes copied sample files from the dataset's `.training_runs/` folder first, then deletes the run record from the database. Deleting a parent run safely clears the parent link on child runs rather than deleting them.

## Refreshing live runs with Sync

For any run imported from a local folder, click **Sync** to pull in new checkpoints, newly generated samples, and updated loss logs without re-importing from scratch:

- **Preserves your work** — User-written checkpoint notes, checkpoint verdicts, and manually edited base model fields are kept intact. If a sync cannot read a loss log or config (for example, a run whose loss was pasted from CSV), Crucible keeps the previously stored curve and hyperparameters and lists the warnings in the Sync banner instead of wiping them. Sync never deletes samples that were removed from the source folder.
- **Opt-in Auto-sync (60s)** — When at least one **Running** run has a linked source folder, an **`Auto-sync (60s)`** chip appears in the **Training Runs** header (off by default, resetting off whenever you switch datasets). Turning it on polls running runs sequentially every 60 seconds and pauses automatically while the tab is hidden, a modal or zoom dialog is open, or a CLIP check or delete is active.
- **Status promotion** — When the trainer config defines a target step count (`train.steps` in AI-Toolkit, or top-level `steps` / Kohya's `max_train_steps` in Generic Folder) and Sync sees the run reach it, a **Running** or **Stopped** run is promoted to **Completed**.
- **Preserves CLIP cache** — Existing samples whose source file has not changed and whose copied preview is still on disk are skipped untouched, keeping their cached CLIP embeddings and memorization scores.
- **Flags new or changed samples** — Newly added or overwritten samples are staged and swapped in safely, have their CLIP scores cleared, show an amber unchecked badge on a previously checked run (runs never checked show a neutral **Not checked** badge), list the run under **Needs CLIP check**, and offer a **Run CLIP Check** button directly in the Sync banner.
- **Respects selective import** — Steps you intentionally unchecked during import stay skipped on Sync, while brand-new steps are added automatically.

## Loss curve and sample comparison

Use the **`A`** and **`B`** compare pills on any run card or table row to choose runs for side-by-side inspection.

### What Changed (A → B)

When two distinct runs are selected as **A** and **B**, a collapsible **What Changed (A → B)** strip appears between the runs panel and the loss chart:

- Starts collapsed to a one-line summary showing up to four top differences as compact chips (plus **`+N more`** when additional settings differ, **`No differences`** when identical, or **`No differences in the fields shown`** when unshown raw fields differ).
- Expands to two side-by-side tables — **Hyperparameters** (including nested optimizer/EMA settings, sampling settings, and multi-dataset entries) and **Frozen Dataset Snapshot** (image count, captions, resolution, target resolution, caption token limit, quality scores, and attribute mix) — with a **Show unchanged** toggle to inspect matching fields too.

### Loss Curve Comparison

The collapsible **Loss Curve Comparison** panel plots primary training loss for **Run A** and (optionally) **Run B** on the same chart:

- Displays summary stats including loss source (**`loss_log.db`** or **`CSV`**), minimum loss (and the step where it occurred), and final loss, with an interactive hover readout showing exact step, smoothed and raw loss (`ema … (raw … ±…)` when smoothing or bucket standard deviation is present), optional secondary metric, and learning rate.
- **Smoothing** — Defaults to **EMA 0.85** (bold smoothed curve with the raw curve drawn faintly behind it) when every plotted run has 20 or more points, and falls back to **Raw** below 20 points. Switch between **Raw**, **EMA 0.6**, **EMA 0.85**, and **EMA 0.95** at any time.
- **Clip spikes (p5–p95)** — Toggle to clamp the primary loss Y-axis to the 5th–95th percentiles (showing a **`Y clipped p5–p95`** caption) so isolated loss spikes do not flatten the rest of the curve. Out-of-range checkpoint markers stay pinned to the plot edge so they remain clickable.
- **`±σ band` volatility overlay** — Toggle **`±σ band`** (visible when downsampled buckets carry standard deviation) to shade a `±1σ` band behind each loss curve so noisy intervals stand out without turning off smoothing.
- **LR & widened secondary metrics (Right Y-axis)** — Toggle **`LR`** (when learning rate is logged) or overlay a dashed secondary metric (`val_loss`, `loss_*`, `ema_loss*`, `grad_norm*`, `grad_*`, `timestep_*`, or `t_bucket_*`, up to 16 keys). Non-loss metrics and metrics on a different scale automatically route to a right-hand Y-axis; if **`LR`** is enabled at the same time, the secondary metric owns the right-hand axis ticks while **`LR`** plots normalized across the chart labeled **`LR (scaled)`** (exact `lr` remains in the hover readout).
- **Steps / Epochs / Samples X-axis** — Switch between training **Steps**, **Epochs**, and **Samples** seen. When epochs are computed from dataset size, repeats, and resolutions rather than logged directly, the chart labels the axis **`Epochs (approx.)`**. Modes that lack required metadata (such as batch size, or computed epochs on multi-dataset runs without logged epochs) stay disabled with an explanatory tooltip.
- **Clickable checkpoint markers & verdicts** — Imported checkpoint steps appear as clickable, keyboard-focusable buttons (`Enter` / `Space`) along the curve with an active halo and dashed vertical guide; activating a marker jumps that side's step in **Compare A vs B** directly to that checkpoint. Rated checkpoints show distinct marker shapes: a green star for **Sweet spot**, a blue hollow ring for **Underfit**, an orange triangle for **Overcooked**, and a red crossed circle for **Artifacted**.
- Curves are compacted to at most 160 uniform bucket-averaged points preserving the exact first and last steps (computing per-bucket `loss_std` on multi-point buckets), while the exact minimum loss and step remain in the legend summary.

### Checkpoint Sample Comparison

Switch between two views using the segmented toggle:

- **Hot Culprits strip** — Whenever loaded checkpoints contain samples with CLIP cosine **0.85 or higher** (or flagged memorization hits), a collapsible **Hot Culprits** bar appears above the prompt groups showing the culprit count (`8 of N` when more than eight exist) and peak cosine. Expand it to scan up to eight recurring training images and click any card to inspect that training image.
- **Compare A vs B** — Places Run A and Run B side by side across the full panel width using separate run and step selectors for each side (plus a swap button), aligning samples by prompt index alongside the prompt text (showing both prompts when A and B differ) and seed so you can judge detail, adherence, and drift across two iterations.
- **Step progression** — Shows a single run's samples advancing step by step across checkpoints, paired with a collapsible vertical **Checkpoint notes & verdicts** table (highlighting the active A/B step with a left accent bar, plus a **Noted / rated** toggle and search across steps, verdicts, and notes) where you can tag each checkpoint as **Sweet spot**, **Underfit**, **Overcooked**, or **Artifacted** and record observations (such as *"best likeness"* or *"overcooked hands"*).
- **Zoom viewer** — Click any sample in either view to inspect it full-size, step through visible samples with `ArrowLeft` / `ArrowRight` (`Home` / `End` to jump to first or last), and set that checkpoint's verdict pills or edit its notes right inside the zoom dialog. In **Compare A vs B** mode, hold **`Space`** (or press and hold **`Hold Space: Peek`**) to flicker instantly to the paired run's sample for that prompt without losing your place. When a sample has a matched training culprit, toggle **`Compare culprit`** to open an inline 50/50 split beside the nearest training image right inside the dialog.

Both views support **prompt search** and a **Flagged only** toggle to isolate samples that tripped the CLIP memorization threshold.

## CLIP memorization check

Click **CLIP Check** on a run card (**CLIP** in the table view) and confirm **Run CLIP check** to compare every copied checkpoint sample against your training corpus using CLIP ViT-L/14 embeddings. The check runs as a background job with live progress in the [top bar](workspace.md#background-jobs--the-top-bar) and reuses cached embeddings for unchanged samples.

- **Corpus precedence** — Crucible checks against the linked **Export** image list first. If no export is linked, it falls back to the linked **Version** snapshot; if neither is linked, it checks all **live** images in the dataset.
- **Threshold, options & alert banner** — The default cosine similarity threshold is **`0.92`** (strictly above the threshold flags a sample; you can adjust the threshold per check), alongside **Force re-embed training samples** (re-computes sample CLIP vectors from disk) and **Job label (optional)**. When any sample is flagged, a red **CLIP Memorization Alert** banner appears at the top of the page alongside cosine badges on the affected samples.
- **Missing-embeddings notice** — Images without a stored CLIP embedding are not compared. If some or all corpus images lack embeddings (or were deleted after the export or snapshot), Crucible reports the exact count alongside coverage (or shows **No corpus embeddings** when none exist). Run **Style embeddings · CLIP** on [Score images](scoring.md) to generate missing dataset CLIP embeddings, then re-run the check.
- **Inspecting the culprit image** — Click **`Inspect culprit`** beneath a sample (or in the zoom dialog) or **`Inspect culprit in Gallery`** on the alert banner to jump directly to the matched training image in [Image Detail](image-detail.md) (or open it beside the Training page in Split View) to verify whether the LoRA is memorizing that training image.

## Working with the Dataset Analyst

Click **`Ask Analyst`** in the header to open [Analyst Chat](analyst-chat.md) beside the Training page. Whenever a dataset has at least one saved training run and **Numbers** is enabled in **What gets sent**, tool-capable models automatically gain three read-only training tools (`list_training_runs`, `compare_training_runs`, and `view_training_samples`, which also requires a vision-capable model with **Images** enabled) and a built-in training workflow guide. Datasets with zero training runs get no training tools, workflow guide, or run facts in the Analyst prompt.

Ask the Analyst to compare `v1` and `v2` hyperparameters, inspect loss trends alongside frozen dataset stats, visually review checkpoint samples (including 2×2 contact sheets), or examine flagged memorization hits alongside their culprit dataset images.

### Privacy boundary

Crucible enforces strict privacy separation between your local trainer files and what an LLM can ever read:

- **Never sent to any LLM** — Raw YAML/JSON config files (`Raw Config`), full host disk paths (`source_dir`), import configurations, and checkpoint weight filenames are strictly local UI data and are never exposed to Analyst tools.
- **Controlled by What gets sent** — All other run fields follow the active toggles in [What the Analyst Sees](analyst-context.md#what-gets-sent) and [Analyst Tools](analyst-tools.md#how-tool-lookups-behave): numeric metrics, allowlisted technical settings (such as optimizer, scheduler, dtype, sampler, and network type), sanitized base model names, loss summaries/curves, and memorization scores follow **Numbers** (unrecognized text settings are omitted with only a count); run, parent, and snapshot names plus frozen dataset attributes follow **Name and goal**; run and checkpoint notes follow **Notes**; trigger words follow **Tags**; config captions follow **Captions**; sample prompts follow **Prompts**; sample and culprit filenames follow **File names**; and viewing sample images follows **Images** plus your provider's vision gates.
