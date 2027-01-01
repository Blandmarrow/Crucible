# Training Inspection & Analysis

Inspect imported LoRA runs side by side on the **Training** page: diff hyperparameters and frozen dataset snapshots, plot smoothed loss curves and CLIP/aesthetic trajectories, tag checkpoint verdicts while comparing samples, run CLIP memorization checks, and review iterations with the Dataset Analyst.

For importing runs, managing run cards and tables, and refreshing live runs with Sync, see [Training](training.md).

## Loss curve and sample comparison

Use the **`A`** and **`B`** compare pills on any run card or table row to choose runs for side-by-side inspection.

### What Changed (A → B)

When two distinct runs are selected as **A** and **B**, a collapsible **What Changed (A → B)** strip appears between the runs panel and the loss chart:

- Starts collapsed to a one-line summary showing up to four top differences as compact chips (plus **`+N more`** when additional settings differ, **`No differences`** when identical, or **`No differences in the fields shown`** when unshown raw fields differ).
- Expands to two side-by-side tables — **Hyperparameters** (including nested optimizer/EMA settings, sampling settings, and multi-dataset entries) and **Frozen Dataset Snapshot** (image count, captions, resolution, target resolution, caption token limit, quality scores, and attribute mix) — with a **Show unchanged** toggle to inspect matching fields too.

### Loss Curve Comparison

The collapsible chart panel opens with a **`Loss`** | **`CLIP Trajectory`** tab strip (defaulting to **`Loss`**) and plots primary training loss for **Run A** and (optionally) **Run B** on the same chart:

- Displays summary stats including loss source (**`loss_log.db`** or **`CSV`**), minimum loss (and the step where it occurred), and final loss, with an interactive hover readout showing exact step, loss (`loss … ±…` in **Raw** mode, or `ema … (raw … ±…)` when smoothing is active, with `±…` shown whenever bucket standard deviation is present), optional secondary metric, and learning rate.
- **Smoothing** — Defaults to **EMA 0.85** (bold smoothed curve with the raw curve drawn faintly behind it) when every plotted run has 20 or more points, and falls back to **Raw** below 20 points. Switch between **Raw**, **EMA 0.6**, **EMA 0.85**, and **EMA 0.95** at any time.
- **Clip spikes (p5–p95)** — Toggle to clamp the primary loss Y-axis to the 5th–95th percentiles (showing a **`Y clipped p5–p95`** caption) so isolated loss spikes do not flatten the rest of the curve. Out-of-range checkpoint markers stay pinned to the plot edge so they remain clickable.
- **`±σ band` volatility overlay** — Toggle **`±σ band`** (offered when at least one plotted run has 318 or more logged rows so every downsampled interior bucket carries a standard deviation; runs imported before this version need one **Sync** first) to shade a `±1σ` band behind each qualifying loss curve. While **`±σ band`** is on and **Clip spikes** is off, the Y-axis widens automatically to fit `mean ± σ`; with **Clip spikes** on, the band stays clipped to the p5–p95 range.
- **LR & widened secondary metrics (Right Y-axis)** — Toggle **`LR`** (when learning rate is logged) or overlay a dashed secondary metric (`val_loss`, `loss/*`, `loss_*`, `ema_loss*`, `grad_norm*`, `grad/*`, `grad_*`, `timestep/*`, or `t_bucket_*`, up to 16 keys). Non-loss metrics and metrics on a different scale automatically route to a right-hand Y-axis; if **`LR`** is enabled at the same time, the secondary metric owns the right-hand axis ticks while **`LR`** plots normalized across the chart labeled **`LR (scaled)`** (exact `lr` remains in the hover readout).
- **Steps / Epochs / Samples X-axis** — Switch between training **Steps**, **Epochs**, and **Samples** seen. When epochs are computed from dataset size, repeats, and resolutions rather than logged directly, the chart labels the axis **`Epochs (approx.)`**. Modes that lack required metadata (such as batch size, or computed epochs on multi-dataset runs without logged epochs) stay disabled with an explanatory tooltip.
- **Clickable checkpoint markers & verdicts** — Imported checkpoint steps appear as clickable, keyboard-focusable buttons (`Enter` / `Space`) along the curve with an active halo and dashed vertical guide; activating a marker jumps that side's step in **Compare A vs B** directly to that checkpoint. Rated checkpoints show distinct marker shapes: a green star for **Sweet spot**, a blue hollow ring for **Underfit**, an orange triangle for **Overcooked**, and a red crossed circle for **Artifacted**.
- Curves are compacted to at most 160 uniform bucket-averaged points preserving the exact first and last steps (computing per-bucket `loss_std` on multi-point buckets), while the exact minimum loss and step remain in the legend summary.

### CLIP Trajectory

Switch the chart header tab to **`CLIP Trajectory`** after running a **CLIP Check** on a run with checkpoints to track style pickup, memorization, mode collapse, drift, and sample aesthetics across steps:

- **Run scope (`A` | `B` | `A vs B`)** — Inspect **Run A**, **Run B**, or overlay both (**Run A** renders solid lines with filled markers; **Run B** renders dashed lines with hollow markers).
- **Toggleable CLIP curves (Left Y-axis)** — Enable or disable **Style Centroid** (mean cosine similarity to the training corpus centroid — tracks style absorption), **Max-NN** (peak nearest-neighbor cosine with a dashed memorization threshold line, default `0.92`), **Mode Collapse** (mean pairwise cosine across distinct prompts at the same step — rising values warn of prompt bleed or collapse; requires two or more prompts), **Step-0 Drift** (mean cosine distance from step 0), and **Step Δ** (step-to-step visual movement).
- **Aesthetic curve (Right Y-axis, `1–10`) & dataset baseline comparability** — Plots mean checkpoint sample aesthetic scores on the right-hand axis, with a **`V2.5`** | **`LAION`** switcher whenever both scorers were recorded. Crucible draws the dashed dataset average baseline **only** when the plotted curve's scorer matches the run's frozen dataset scorer (`aesthetic_model`); if the dataset used a different scorer, mixed scorers, or has an unknown scorer, Crucible omits the baseline and shows a one-line non-comparability disclaimer because LAION and Aesthetic V2.5 scales are not directly comparable.
- **Clickable verdict markers** — Checkpoint markers share the same verdict shapes and click/keyboard navigation as the **Loss** tab, jumping directly to that step in Sample Comparison.

### Checkpoint Sample Comparison

Switch between two views using the segmented toggle:

- **Hot Culprits strip** — Whenever loaded checkpoints contain samples with CLIP cosine **0.85 or higher** (or flagged memorization hits), a collapsible **Hot Culprits** bar appears above the prompt groups showing the culprit count (`8 of N` when more than eight exist) and peak cosine. Expand it to scan up to eight recurring training images and click any card to inspect that training image.
- **Compare A vs B** — Places Run A and Run B side by side across the full panel width using separate run and step selectors for each side (plus a swap button), aligning samples by prompt index alongside the prompt text (showing both prompts when A and B differ) and seed so you can judge detail, adherence, and drift across two iterations. Once the page picks runs for A, B, and **Step progression**, those runs stay pinned so background Auto-sync updates never swap them out from under you; if you have not explicitly chosen a step for a run, its step selector keeps following that run's newest sampled step as new checkpoints arrive.
- **Step progression** — Shows a single run's samples advancing step by step across checkpoints, paired with a collapsible vertical **Checkpoint notes & verdicts** table (highlighting the active A/B step with a left accent bar, plus a **Noted / rated** toggle and search across steps, verdicts, and notes) where you can tag each checkpoint as **Sweet spot**, **Underfit**, **Overcooked**, or **Artifacted** and record observations (such as *"best likeness"* or *"overcooked hands"*).
- **Zoom viewer** — Click any sample in either view to inspect it full-size, step through visible samples with `ArrowLeft` / `ArrowRight` (`Home` / `End` to jump to first or last), and set that checkpoint's verdict pills or edit its notes right inside the zoom dialog. In **Compare A vs B** mode, hold **`Space`** (or press and hold **`Hold Space: Peek`**) to flicker instantly to the paired run's sample for that prompt without losing your place. When a sample has a matched training culprit, toggle **`Compare culprit`** to open an inline 50/50 split beside the nearest training image right inside the dialog.

Both views support **prompt search** and a **Flagged only** toggle to isolate samples that tripped the CLIP memorization threshold.

## CLIP memorization check

Click **CLIP Check** on a run card (**CLIP** in the table view) and confirm **Run CLIP check** to compare every copied checkpoint sample against your training corpus using CLIP ViT-L/14 embeddings. The check runs as a background job with live progress in the [top bar](workspace.md#background-jobs--the-top-bar) and reuses cached embeddings for unchanged samples.

- **Corpus precedence** — Crucible checks against the linked **Export** image list first. If no export is linked, it falls back to the linked **Version** snapshot; if neither is linked, it checks all **live** images in the dataset.
- **Threshold, aesthetic scoring & alert banner** — The default cosine similarity threshold is **`0.92`** (strictly above the threshold flags a sample; you can adjust the threshold per check), alongside **Force re-embed training samples** (re-computes sample CLIP vectors from disk) and **Job label (optional)**. Every check computes per-checkpoint CLIP trajectories and runs zero-VRAM **CPU LAION** aesthetic scoring automatically when local LAION weights are cached. Enable **`Also score samples with Aesthetic V2.5 (GPU)`** (pre-checked automatically when the run's frozen dataset was scored with Aesthetic V2.5) to run a second GPU pass for Aesthetic V2.5 checkpoint curves. When any sample is flagged, a red **CLIP Memorization Alert** banner appears at the top of the page alongside cosine badges on the affected samples.
- **Missing-embeddings notice** — Images without a stored CLIP embedding are not compared. If some or all corpus images lack embeddings (or were deleted after the export or snapshot), Crucible reports the exact count alongside coverage (or shows **No corpus embeddings** when none exist). Run **Style embeddings · CLIP** on [Score images](scoring.md) to generate missing dataset CLIP embeddings, then re-run the check.
- **Inspecting the culprit image** — Click **`Inspect culprit`** beneath a sample (or in the zoom dialog) or **`Inspect culprit in Gallery`** on the alert banner to jump directly to the matched training image in [Image Detail](image-detail.md) (or open it beside the Training page in Split View) to verify whether the LoRA is memorizing that training image.

## Working with the Dataset Analyst

Click **`Ask Analyst`** in the header to open [Analyst Chat](analyst-chat.md) beside the Training page. Whenever a dataset has at least one saved training run and **Numbers** is enabled in **What gets sent**, tool-capable models automatically gain three read-only training tools (`list_training_runs`, `compare_training_runs`, and `view_training_samples`, which also requires a vision-capable model with **Images** enabled) and a built-in training workflow guide. Datasets with zero training runs get no training tools, workflow guide, or run facts in the Analyst prompt.

Ask the Analyst to compare `v1` and `v2` hyperparameters, inspect loss trends, relative pace, and CLIP/aesthetic trajectories alongside frozen dataset stats, review checkpoint verdicts and sweet-spot steps, examine Top-5 Hot Culprits and flagged memorization hits beside their dataset images, or visually inspect checkpoint samples (including 2×2 contact sheets).

### Privacy boundary

Crucible enforces strict privacy separation between your local trainer files and what an LLM can ever read:

- **Never sent to any LLM** — Raw YAML/JSON config files (`Raw Config`), full host disk paths (`source_dir`), import configurations, checkpoint weight filenames, and raw wall-clock timestamps (`started_at_unix`, `last_step_at_unix`) are strictly local UI data and are never exposed to Analyst tools.
- **Controlled by What gets sent** — All other run fields follow the active toggles in [What the Analyst Sees](analyst-context.md#what-gets-sent) and [Analyst Tools](analyst-tools.md#how-tool-lookups-behave): numeric metrics (including relative pace, pause-clamped elapsed duration, widened/CLIP trajectory metrics, and Top-5 Hot Culprits `[[image:N]]` links), allowlisted technical settings, sanitized base model names, loss summaries/curves, and memorization scores follow **Numbers** (unrecognized text settings are omitted with only a count); run, parent, and snapshot names plus frozen dataset attributes follow **Name and goal**; run notes, checkpoint notes, checkpoint verdicts, and sweet-spot steps follow **Notes**; trigger words follow **Tags**; config captions follow **Captions**; sample prompts follow **Prompts**; sample and culprit filenames follow **File names**; and viewing sample images follows **Images** plus your provider's vision gates.
