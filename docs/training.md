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

When a dataset has no saved runs yet, the Training page shows an empty state with shortcuts to **+ Import Run** and **Go to Export**.

## Adding a training run

Click **`+ Import Run`** in the header to open the preview-first import dialog. Crucible reads your trainer folder strictly **read-only** — it never writes to or modifies your trainer directory, and no sample images are copied until you review the preview and confirm.

Three import modes are available:

### AI-Toolkit

Point **Source folder** at an AI-Toolkit run directory:

- **Automatic config & loss parsing** — Reads `config.yaml` (falling back to `.job_config.json`) up to 512 KB, extracts normalized hyperparameters (scrubbing host paths and secret keys), and reads native `loss_log.db` automatically when present. You can also supply an explicit CSV loss file or paste CSV text to override `loss_log.db`.
- **Automatic export provenance** — Probes the dataset folder referenced in the trainer config for `.crucible-export.json` (both inside the concept folder and in its parent directory for Plain exports) and verifies it against your live database. Matching exports auto-fill the linked **Export**, **Snapshot** (with a **clean** or amber **dirty** badge if the dataset changed after the snapshot), and **Image Set**. If the sidecar is marked stale or conflicts with a snapshot you selected manually, Crucible warns you and skips auto-linking.
- **Checkpoints & samples** — Matches sample images in `samples/` and `.safetensors` checkpoints in the run root, keeping each sample's prompt text and seed.
- **Selective import** — Preview parsed hyperparameters, warnings, and discovered checkpoints, then uncheck any steps you want to skip before copying samples into the dataset.

### Generic Folder

Use **Generic Folder** for Kohya (`sd-scripts`), SimpleTuner, OneTrainer, or any custom folder of preview images:

- **Folder & sample subfolder** — Pick the run's root folder and optionally specify a relative **Sample subfolder** (for example, `sample` or `previews`).
- **Live step-regex tester** — Crucible includes built-in step patterns (covering common `step_1000`, `__000001000_`, and Kohya naming styles), or you can enter a custom regular expression with a capturing group for the step number and test it live against the filenames in your folder before importing.
- **Optional config & manual hyperparameters** — Attach an optional YAML or JSON config file and/or enter key-value hyperparameters manually; host paths and secret keys are stripped automatically.
- **CSV loss log** — Provide a CSV file path or paste CSV text (up to 20 MB). Headers are matched case-insensitively and require a step column (`step` or `global_step`) plus a primary loss column (`loss`, `loss/loss`, or `train_loss`), with optional `lr` / `learning_rate`, `epoch`, `val_loss`, and extra `loss_*` / `loss/*` columns.
- **Manual links & selective checkpoints** — Choose a linked **Export**, **Snapshot**, and optional **Parent run** (`v1 → v2` lineage), review discovered steps, and pick which checkpoints to import.

### Notes-Only Run

Create a **Notes-Only Run** when you want to log a training experiment without a local output folder (for example, a remote cloud run or a baseline record). Only a **Name** is required; you can still set status, base model, architecture, parent run lineage, snapshot/export links, and notes. Because there is no source folder on disk, **Sync** is unavailable on notes-only runs.

## Managing runs

The collapsible **Training Runs** panel lists your runs newest-first and scales to large iteration histories:

- **Cards and Compact table** — Toggle between **Cards** (rich overview with hyperparameter chips, lineage, attribute mix, and loss sparkline) and **Compact table** for denser scanning.
- **Filters** — Narrow runs by search text, **Base model** (populated dynamically from your imported runs), and **Status** (`running`, `completed`, `stopped`, `failed`, or `notes_only`).
- **Lineage & provenance** — Each run displays its parent run (`v1 → v2`), linked export and snapshot (with an amber **dirty** badge when the dataset had un-snapshotted edits at export time), normalized hyperparameter chips, and a frozen **Attribute Mix** bar captured at import time. On datasets without [attribute axes](attributes.md), the Attribute Mix bar stays completely hidden.
- **Inline notes & Edit Run** — Edit **Run notes** directly inline, or open **Edit Run** to update the run's name, status, base model / architecture, parent run, or snapshot/export links. Updating links later does not rewrite the frozen dataset summary captured when the run was imported.
- **Raw Config (local-only privacy)** — Imported runs with a parsed config file include a collapsible **Raw Config** viewer badged **Local UI only — never sent to Analyst**. Raw config files are stored solely for your own reference in the UI and never leave your machine through Analyst Chat.
- **Delete** — Removes copied sample files from the dataset's `.training_runs/` folder first, then deletes the run record from the database. Deleting a parent run safely clears the parent link on child runs rather than deleting them.

## Refreshing live runs with Sync

For any run imported from a local folder, click **Sync** to pull in new checkpoints, newly generated samples, and updated loss logs without re-importing from scratch:

- **Preserves your work** — User-written checkpoint notes and manually edited base model fields are kept intact. If a sync cannot read a loss log or config (for example, a run whose loss was pasted from CSV), Crucible keeps the previously stored curve and hyperparameters and reports a warning instead of wiping them.
- **Preserves CLIP cache** — Existing samples whose source file has not changed and whose copied preview is still on disk are skipped untouched, keeping their cached CLIP embeddings and memorization scores.
- **Flags new or changed samples** — Newly added or overwritten samples are staged and swapped in safely, have their CLIP scores cleared, and flag the run so you know a new **CLIP Memorization Check** is needed.
- **Respects selective import** — Steps you intentionally unchecked during import stay skipped on plain Sync, while brand-new steps are added automatically. You can also supply explicit steps or an updated CSV loss log during Sync.

## Loss curve and sample comparison

Use the **`A`** and **`B`** compare pills on any run card or table row to choose runs for side-by-side inspection.

### Loss Curve Comparison

Plots primary training loss for **Run A** and (optionally) **Run B** on the same chart:

- Displays summary stats including loss source (**`loss_log.db`** or **`CSV`**), total logged steps, minimum loss (and the step where it occurred), and final loss.
- Marks imported checkpoint steps along the curve so you can line up visual sample quality with loss plateaus or overfitting dips.
- Curves are compacted to at most 160 bucket-averaged points while always preserving the exact first step, last step, and global minimum loss step.
- Plots optional **`val_loss`** and auxiliary loss metrics alongside training loss when present in `loss_log.db` or CSV.

### Checkpoint Sample Comparison

Switch between two views using the segmented toggle:

- **Compare A vs B** — Places Run A and Run B side by side for a chosen step, aligning samples by prompt index alongside the prompt text and seed so you can judge detail, adherence, and drift across two iterations.
- **Step progression** — Shows a single run's samples advancing step by step across checkpoints, with inline editable **checkpoint notes** per step so you can record observations (such as *"best likeness"* or *"overcooked hands"*).

Both views support **prompt search** and a **Flagged only** toggle to isolate samples that tripped the CLIP memorization threshold.

## CLIP memorization check

Click **Run CLIP Check** on a run to compare every copied checkpoint sample against your training corpus using CLIP ViT-L/14 embeddings. The check runs as a background job with live progress in the [top bar](workspace.md#background-jobs--the-top-bar) and reuses cached embeddings for unchanged samples.

- **Corpus precedence** — Crucible checks against the linked **Export** image list first. If no export is linked, it falls back to the linked **Version** snapshot; if neither is linked, it checks all **live** images in the dataset.
- **Threshold & alert banner** — The default cosine similarity threshold is **`0.92`** (strictly above the threshold flags a sample; you can adjust the threshold per check). When any sample is flagged, a red **CLIP Memorization Alert** banner appears at the top of the page alongside clickable cosine badges on the affected samples.
- **Missing-embeddings notice** — If some corpus images do not have stored CLIP embeddings yet (or were deleted after the export or snapshot), Crucible reports the exact count alongside coverage. Run scoring on [Score images](scoring.md) to generate missing dataset CLIP embeddings, then re-run the check.
- **Inspecting the culprit image** — Click a flagged sample's cosine badge or **`Inspect culprit in Gallery`** to jump directly to the matched training image in [Image Detail](image-detail.md) (or open it beside the Training page in Split View) to verify whether the LoRA is memorizing that training image.

## Working with the Dataset Analyst

Click **`Ask Analyst`** in the header to open [Analyst Chat](analyst-chat.md) beside the Training page. Whenever a dataset has at least one saved training run, tool-capable models automatically gain three read-only training tools (`list_training_runs`, `compare_training_runs`, and `view_training_samples`) and a built-in training workflow guide. Datasets with zero training runs carry zero extra prompt or tool overhead.

Ask the Analyst to compare `v1` and `v2` hyperparameters, inspect loss trends alongside frozen dataset stats, visually review checkpoint samples (including 2×2 contact sheets), or examine flagged memorization hits alongside their culprit dataset images.

### Privacy boundary

Crucible enforces strict privacy separation between your local trainer files and what an LLM can ever read:

- **Never sent to any LLM** — Raw YAML/JSON config files (`Raw Config`), full host disk paths (`source_dir`), import configurations, and checkpoint weight filenames are strictly local UI data and are never exposed to Analyst tools.
- **Controlled by What gets sent** — All other run fields follow the active toggles in [What the Analyst Sees](analyst-context.md#what-gets-sent) and [Analyst Tools](analyst-tools.md#how-tool-lookups-behave): numeric metrics, allowlisted technical settings (such as optimizer, scheduler, dtype, sampler, and network type), sanitized base model names, loss summaries/curves, and memorization scores follow **Numbers** (unrecognized text settings are omitted with only a count); run, parent, and snapshot names plus frozen dataset attributes follow **Name and goal**; run and checkpoint notes follow **Notes**; trigger words follow **Tags**; config captions follow **Captions**; sample prompts follow **Prompts**; sample and culprit filenames follow **File names**; and viewing sample images follows **Images** plus your provider's vision gates.
