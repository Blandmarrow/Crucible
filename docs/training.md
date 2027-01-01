# Training

Track external LoRA training runs directly alongside the datasets that produced them: import checkpoint samples and loss logs, sync in-progress runs, check for training-data memorization with CLIP, and compare iterations with the Dataset Analyst.

Available from: **Training** under **Ship & Iterate** in the dataset sidebar (`/datasets/:id/training`). Click **`? Guide`** in the header for a quick overview, or open **Training** beside **Gallery** or **Analyst** in [Split View](workspace.md#split-view). For loss curves, side-by-side sample comparison, checkpoint verdicts, CLIP memorization checks, and Analyst integration, see [Training Inspection & Analysis](training-inspection.md).

## The LoRA iteration loop

Crucible does not lock you into a single trainer or run training jobs itself. Instead, the **Training** page closes the feedback loop around whatever external trainer you already use:

1. **[Export](export.md)** a curated dataset (or fixed quota set) — Crucible records the export and writes a `.crucible-export.json` sidecar receipt.
2. **Train externally** in AI-Toolkit, Kohya (`sd-scripts`), SimpleTuner, OneTrainer, or any other trainer.
3. **Import or Sync** the output folder on **Training** to copy checkpoint sample images, parse hyperparameters and loss logs, and link back to the export and [snapshot](versioning.md).
4. **Check memorization** with CLIP nearest-neighbor matching to spot samples that closely replicate specific training images ([details](training-inspection.md#clip-memorization-check)).
5. **Ask Analyst** to compare runs, inspect checkpoint samples, and diagnose overfitting, caption drift, or dataset gaps ([details](training-inspection.md#working-with-the-dataset-analyst)).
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
