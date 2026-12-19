# ComfyUI Generation

Queue prompts and parameters against a running ComfyUI server and import the results straight into a dataset. Crucible drives *your* workflow instead of rebuilding one: you provide a workflow export, pin the inputs you want to vary, and fill a queue of rows. Each row runs in ComfyUI as one prompt, and every output image imports into the dataset with a thumbnail, generation metadata, and optionally the prompt as its caption.

Open **ComfyUI** from any dataset's sidebar. Click **`? Guide`** in the page header for a quick overview.

## Setup

Open **Settings → ComfyUI** to configure three global settings shared by every dataset. **Server URL** and **Workflow folder** require **Save**; the Strata checkbox saves immediately.

- **Server URL** — base URL of your ComfyUI server, default port 8188 (for example, `http://127.0.0.1:8188`). **Test connection** checks reachability before you save. Crucible's backend contacts the server (not your browser), so a ComfyUI on another machine or in a container needs an address reachable from the Crucible host.
- **Workflow folder** — default folder searched by **Scan folder…**. Use **Browse…** to pick it. This path is on the machine running Crucible.
- **Unload local Strata server before ComfyUI generates** — off by default, saves immediately (click its **?** tip for a summary). Enable this when **Strata** (a local LLM server) shares a GPU too small for both Strata and ComfyUI (Strata fills most of a 16 GB card). Before any manual or automated generation, Crucible unloads local Strata models (`localhost` or `127.0.0.1`); other LLM servers are untouched. Strata stays running and reloads automatically on the next request (~1 minute), so set that provider's timeout to at least `600` s. Leave off if your GPU fits both.

Optionally, install the **CrucibleBridge** extension in ComfyUI so **Sync from canvas** can pull your currently open workflow—see [extras/ComfyUI-CrucibleBridge/README.md](../extras/ComfyUI-CrucibleBridge/README.md). Without it, syncing falls back to the last prompt queued in ComfyUI.

## Plans

A **plan** holds one workflow template, its pinned parameters, and a queue of rows. A dataset can have as many plans as you like—typically one per workflow or experiment.

- The plan list appears on the left of the **Rows** section with each plan's row count. A blue dot means it is running; a red dot means some rows failed. Click a plan to open it. Return to the **Rows** tab to switch plans.
- Click **New plan** to create one; plan names must be unique within a dataset. A plan's **⋯** menu offers **Rename…**, **Duplicate…**, and **Delete…**. Deleting a plan discards its rows but keeps all generated images. **Delete…** is disabled while the plan is running or generating prompts, and blocked while an automated run on it is running or paused.
- **Duplicate…** copies the workflow, pins, folders, and blueprint into a new plan. Leave **Include its N rows, reset to pending** checked to copy its rows as pending too. Runs and images are not copied.
- Each plan has three tabs: **Rows** (the queue), **Workflow & Pins** (the template), and **Blueprint** (a structured queue builder).
- The plan name, section tabs, and **Run** bar stay pinned at the top as you scroll on every tab.
- Crucible remembers the last plan and tab you opened in each dataset.

## Loading a workflow

Five ways to load a workflow into a plan from the **Workflow & Pins** tab:

| Route | Use it when |
|---|---|
| Paste into **Workflow template** | You have the API JSON on your clipboard |
| **Load .json file** | The export is a file on the machine running your browser |
| **Scan folder…** | You keep exports in a folder on the Crucible host—lists every `.json` found, badged by format, and loads only API-format files |
| **Sync from canvas** | You want the workflow currently open in ComfyUI without re-exporting |
| **Copy from plan…** | Another plan, in this dataset or any other, already has the workflow you want |

**Only API-format workflows work.** A standard ComfyUI save (including `.json` files in your `workflows` folder) is *UI-format*, which stores canvas layout and cannot run directly. Crucible detects UI-format files and asks for an API export instead. In ComfyUI, use **Workflow → Export (API)**, or enable dev mode and use **Save (API Format)**. That is why **Scan folder…** can find many files while offering none to load.

**Sync from canvas** previews what it found—the live canvas (via CrucibleBridge) or your last queued prompt—before replacing anything. It also lists pins that will be dropped because those inputs no longer exist; matching pins stay intact.

**Copy from plan…** lets you pick a dataset and plan, displays its node and pin counts, and loads its workflow into the editor. Keep **Also copy its pinned parameters and output settings** checked to bring along its pins, **Import images from**, and **Output is synthetic** settings. Uncheck it to keep this plan's existing pins. Nothing changes until you click **Save**. To copy a blueprint instead, use **Copy from plan…** on the **Blueprint** tab → [details](comfy-structured.md#copying-a-blueprint-from-another-plan).

**Import images from** controls which nodes' outputs are imported. The default (**Auto — SaveImage outputs**) imports whatever your Save nodes write. Picking nodes explicitly also imports **PreviewImage** outputs without cluttering ComfyUI's output folder. If the workflow has no Save node and no output node is selected, the panel warns you because runs would otherwise produce nothing to import.

**Output is synthetic (self-created)** sets the source and license for imported images. On by default, it records source *ComfyUI* and license *Synthetic (AI-generated)*, attributed to the plan. Turn it off for workflows derived from licensed material (such as img2img or ControlNet using someone else's photographs) so outputs inherit the dataset's source and license defaults and restrictive licenses still reach `CREDITS.md`. Because one dataset often mixes both types of plans, this setting lives per plan → [details](provenance.md).

## Pinning parameters

A pin exposes one workflow input so the queue can control it. In **Workflow nodes**, search for a node and pin one input or all scalar inputs at once. Each pin gets an **alias** (its label in the queue) and one of two roles:

- **Run default** — one shared value for every row, edited from the chips above the queue. Ideal for steps, CFG, sampler, or model name.
- **per row** — its own column in the queue table so each row can override it. Blank cells fall back to the run default, then to the workflow's own value.

Exactly one pin can be marked as **★ the prompt** (always per-row). It is the target for pasting prompts, importing `.txt` files, the [prompt library](comfy-queue.md#prompt-library), LLM prompt generation, and **Prompt as caption**. Until you mark one pin as the prompt, those tools stay disabled.

Integer parameters—especially seeds—support a mode when a row leaves the cell blank:

| Mode | Effect |
|---|---|
| **Fixed** | Uses the run default, or the workflow's value |
| **🎲 Random per row** | Picks a new random integer for every row |
| **+1 Increment per row** | Adds the row's position in the run to the run default (or workflow value) |

## Building the queue

Use the **Rows** tab to build your queue manually, by pasting or importing prompts, with an LLM, from the prompt library, or from another plan. Each row can set its own destination folder so a single run creates a full folder tree → [ComfyUI Queue](comfy-queue.md).

## Running

The **Run** bar stays at the top of every tab. Set an optional **Base folder** (each row's folder nests underneath it) and toggle **Prompt as caption** to write each row's prompt into its image caption and `.txt` sidecar. Then start the run:

- **Run pending** — runs every waiting row (the usual choice). Failed rows are skipped until you click **Reset failed**.
- **Run all** — runs every row regardless of status, re-running completed prompts to create fresh images.

To run specific rows only, check them on the **Rows** tab and click **Run selected** in the selection bar → [ComfyUI Queue](comfy-queue.md#building-the-queue).

The full folder tree appears in the gallery sidebar as soon as the run starts, before the first image is imported. Canceling partway leaves unreached folders empty; delete them from the gallery if you do not need them.

Rows run one at a time with live progress on the page and in the top bar. Images appear in the gallery as they import, without waiting for the whole run to finish. Each plan runs one job at a time, while different plans can run concurrently.

- **Error handling:** Failures stop at the affected row. Crucible marks the row failed with the error attached, leaves no partial imports behind, and moves to the next row. If ComfyUI only partly accepts a workflow (for example, one output fails validation because of a missing model), Crucible fails the row with ComfyUI's error and removes the queued prompt instead of importing incomplete outputs.
- **Canceling:** Click **Cancel** in the progress bar to stop the run and return the in-flight row to pending. Only Crucible's own prompt is removed from ComfyUI; anything you queued from the ComfyUI canvas keeps running.
- **Timeouts and disconnects:** If a row times out, Crucible removes its prompt from ComfyUI before sending the next row. If ComfyUI does not release the timed-out prompt, the run stops instead of piling up prompts. If the server becomes unreachable, the run stops and leaves untouched rows pending so you can fix the server and re-run without waste.

## Common problems

**Test connection fails, or a run cannot reach ComfyUI.** Make sure ComfyUI is running and reachable *from the Crucible host*. `127.0.0.1` refers to the machine running Crucible, so ComfyUI on another PC, in Docker, or in WSL needs its network address instead of localhost.

**"This looks like a UI-format export" — or a folder scan finds files it will not load.** The file is a canvas save rather than an API export. In ComfyUI, use **Workflow → Export (API)** and load that file instead.

**Rows fail with a message about output nodes.** The workflow has no Save node, or nodes chosen in **Import images from** no longer exist after a sync. Select the node whose images you want under **Import images from**.

**Prompt tools are grayed out.** No pin is marked as **★ the prompt** yet—mark one on the **Workflow & Pins** tab.
