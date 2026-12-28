# Automated Runs

An automated run takes a ComfyUI plan all the way to a training-ready export automatically. It fills every short folder in the plan's blueprint (the structured folder-and-prompt plan), generates the images, scores them, captions them, and exports the dataset one stage after another. A run can also repeat in passes—generating and filtering images against a quality bar until every folder holds enough passing images (see [Repeating a run](repeating-runs.md)).

Open **Runs** from any dataset's sidebar (under **Automate**). Click **`? Guide`** in the page header for a quick overview. The page has two tabs:

- **ComfyUI Runs** — Configure, follow, and review automated ComfyUI generation-to-export pipelines (requires an existing ComfyUI plan with a workflow, a pinned prompt ★, and either queued rows or a blueprint; see [ComfyUI Generation](comfyui.md) and [ComfyUI Blueprints](comfy-structured.md)).
- **Analyst Plans** — Dataset-wide list of active, paused, completed, and canceled [Plan-and-Run](analyst-plan-and-run.md) curation plans across all Analyst chat threads, showing status, step progress, provider/model, token usage vs. cap, clickable emitted Image Set pills, and **Open in Chat** / **Resume / Review** actions.

For caption and export form options, dry runs, and saved recipes, see [Setting up a run](run-setup.md). For repeating passes and safety limits, see [Repeating a run](repeating-runs.md).

## The stages

Stages always execute in the order below. A new form starts with **Fill the blueprint**, both VRAM stages, **Generate**, and **Score** enabled. **Caption** and **Export** start off—turn on or off any stage you need.

| Stage | What it does |
|---|---|
| **Snapshot the dataset** | Off by default. Saves a dataset snapshot before changing anything so you can restore it from the Versions page. Runs once before the first pass; skipped (and noted) if versioning is off in Settings. |
| **Fill the blueprint** | Same as **Top up** on the Blueprint tab: adds rows for every short folder and resets failed rows to pending. Skipped if the plan has no blueprint (the run generates pending rows instead). |
| **Rewrite prompts** | Off by default; requires **Fill the blueprint**. Uses an LLM to rewrite new template prompts into prose before generating for the scenarios you check (see below). |
| **Unload the rewrite model** | Frees GPU memory held by the rewrite model before ComfyUI runs. Runs only with **Rewrite prompts**. A local **Strata** server (a local LLM server) is unloaded only when **Settings → LLM Providers → Share GPU between local LLMs, ComfyUI, and local ML models** is on ([details](llm-providers.md#local-gpu-handoff)); Strata reloads its model automatically on the next pass. |
| **Free VRAM for ComfyUI** | Unloads Crucible's own models (captioners and scorers) so ComfyUI has the GPU. Also unloads loaded local Strata, LM Studio, and Ollama models if **Share GPU between local LLMs, ComfyUI, and local ML models** is enabled. |
| **Generate** | Runs the queued rows through ComfyUI, filing each image in its row's folder under the optional base folder. |
| **Free ComfyUI's VRAM** | Asks ComfyUI to unload its models so Crucible's scorers and captioners have the GPU. If your ComfyUI server cannot unload, the run notes it and continues. |
| **Score** | Scores only the new images from this run. Technical scoring always runs to detect duplicates; aesthetic scoring is optional. |
| **Gate** | Off by default; requires **Score**. Checks each new image against your quality criteria and moves failures to a `rejects/` folder (see below). |
| **Caption** | Captions only the new images using your settings from [Setting up a run](run-setup.md#caption-and-export-settings). **Caption images that already have a caption** starts on because ComfyUI runs save each prompt as the image's initial caption. |
| **Unload the caption model** | On by default; runs only with **Caption**. Unloads the captioning model from the GPU (LM Studio 0.4+, Ollama, or Crucible's built-in captioners). Older LM Studio versions stay loaded, and the run notes it and continues. |
| **Export** | Exports the entire dataset to your chosen folder using the settings in [Setting up a run](run-setup.md#caption-and-export-settings). Duplicates, watermarked images, and gate-rejected images are excluded by default. |

A stage with nothing to do is **skipped** rather than run on the whole dataset. If a run produces no new images, scoring and captioning are skipped and existing images remain untouched.

With **Share GPU between local LLMs, ComfyUI, and local ML models** off (the default), external LLMs are unloaded only after **Rewrite prompts** and after **Caption**—so a model already loaded in LM Studio when a run starts stays loaded through generating and scoring unless **Rewrite prompts** is enabled. With that setting on, **Free VRAM for ComfyUI** unloads loaded local Strata, LM Studio, and Ollama models before generating.

## The gate

The gate decides which generated images count toward your dataset. Choose what to reject:

- **Blurry, noisy, near-uniform, or duplicate** images (all four are checked by default).
- **Watermarked** or **NSFW** images (checking these enables those checks during **Score**).
- **An aesthetic score below** a chosen threshold (available when aesthetic scoring is enabled).

Any image whose pixels changed after scoring always fails the gate.

Rejected images are **moved, not deleted**. Crucible moves them into `rejects/` under the run's base folder while keeping their subfolder path (for example, `knights/iron_knight` becomes `rejects/knights/iron_knight`). They receive the **Gate-rejected** flag, which excludes them from folder targets, captioning, and export; you can filter by **Gate-rejected** in the Gallery. Moving an image back out of `rejects/`, copying it to another dataset, or renaming or deleting the `rejects` folder clears the flag so it counts again.

## Rewriting inside a run

If any blueprint scenario has **Rewrite into prose (LLM)** enabled, turn on **Rewrite prompts**, check the scenarios the run may rewrite, and choose a provider and model. Checking a scenario acts as your approval, just like the Rewrite dialog. Each pass rewrites only the rows it is about to generate.

If a folder's rewrite fails, that folder is skipped for the current pass—its template prompts wait and are never generated raw. In a repeating run, the next pass retries it, and a folder that keeps failing is eventually skipped for the rest of the run. A non-repeating run fails if rewriting changed nothing so you can fix the provider and resume. Any rewrite-enabled scenario left unchecked still pauses the run before generating.

## Following a run

While a run is active, the page displays each stage's status (`pending`, `running`, `done`, `skipped`, `failed`, or `cancelled`) and a short summary (such as *4 rows generated* or *12 images exported*). Each active stage also appears in the top bar with the run's name prefixed. Repeating runs group their stages by pass.

### Controls while running

- **Pause** lets the current stage finish, then stops before starting the next one.
- **Resume** continues from the first incomplete stage without redoing finished work or regenerating completed rows. If **Caption** stopped partway, resuming captions only unreached and failed images—images already captioned by that model are skipped, and captions you wrote or edited manually in the caption editor are never overwritten.
- **Cancel** stops the active job and skips all later stages while keeping images already generated. Snapshots cannot stop partway: canceling during a snapshot waits for it to finish and displays `cancelling after the snapshot`. Clicking **Cancel** again ends the run immediately if the snapshot has already finished or is gone.

### Paused runs and locked actions

A paused run has no active job, so Crucible highlights it in two places: an amber dot on its plan in the ComfyUI plan list, and a **Run paused** (or **N runs paused**) chip in the top bar. When paused runs belong to one dataset, the chip links straight to that dataset's **Runs → ComfyUI Runs** tab from any page; when paused runs span multiple datasets, clicking **N runs paused** opens a picker listing each paused run with its dataset name so none are hidden. Crucible pauses every active run when the server restarts, so check for that chip after a restart.

Only one run can be active or paused per dataset at a time. While a run on a plan is running or paused, its **Apply** and **Top up** buttons are blocked so nothing modifies rows between passes. The ComfyUI page grays out other blocked actions with a tooltip explaining why: deleting the plan, **Add row**, **Paste prompts…**, **Import .txt…**, deleting rows, **Add to plan** in the library, and copying or moving rows into the plan.

### Past runs

Completed, failed, and canceled runs appear under **Past runs**. Each entry offers **Delete**, **Use these settings**, **Resume** (if it failed), and **Raise limits and resume** (if a repeating-run limit stopped it; see [Repeating a run](repeating-runs.md)). **Use these settings** and **Raise limits and resume** stay hidden while another run is active. If a run cannot start its first stage, the page shows the error directly instead of "Run started".

## When a run stops on its own

- **A stage failed:** The run identifies the stage and error. Fix the issue, then click **Resume** under **Past runs**.
- **Every item in a stage failed:** If **Generate** fails every row or **Caption** fails every image, the run fails with a summary such as *Generate: every row failed (5 of 5)* and the first error. A stage with partial failures still completes. **Resume** retries the failed items.
- **A stage job was canceled from the top bar:** The run treats that cancellation as a failure so you can resume it later.
- **Crucible restarted:** Active runs return as **paused** at their current stage and wait for you to click **Resume**.
- **Rows await a prose rewrite:** If a blueprint scenario has **Rewrite into prose (LLM)** enabled without **Rewrite prompts** handling it, the run pauses before **Generate** so template prompts are not generated by mistake. Run the rewrite on the ComfyUI page, then click **Resume**.

## Current limits

- A repeating run that gave up on all remaining short folders (instead of hitting a limit) cannot be extended (see [Giving up on a folder](repeating-runs.md#giving-up-on-a-folder)). Start a new run instead—it picks up from current folder counts and generates only what is still missing.
- Snapshots run once at the start. Resuming a run whose snapshot failed takes a fresh snapshot.
