# Repeating a run

A run can repeat in passes until every folder in a plan's blueprint holds enough images that pass your quality bar. This page explains how repeating runs work, their requirements, the safety limits that stop them, and when Crucible gives up on a folder. For pipeline stages and the quality gate, see [Automated Runs](runs.md). For the rest of the start form, see [Setting up a run](run-setup.md).

## Repeating until every folder is full

Check **Repeat until every folder is full** to run in passes. Each pass fills the blueprint, rewrites prompts (if enabled), generates, scores, and gates. At the end of each pass, Crucible recounts every folder; if any folder is still below target, another pass starts for just the missing images. Captioning, unloading the caption model, and exporting run once after the final pass.

Only passing images count toward a folder's target. Images flagged as **duplicates** or **Gate-rejected** by the [gate](runs.md#the-gate) do not count, so the next pass replaces them (the ComfyUI blueprint preview and **Top up** count the same way). Because some images fail the gate, each pass generates extra rows based on that folder's previous **keep rate** (the share of generated images that passed).

A repeating run requires:

- **Fill the blueprint** and **Generate** enabled, plus a blueprint on the chosen plan.
- **A random seed.** If the workflow has a `seed` or `noise_seed` input, pin it on the ComfyUI page with **🎲 Random per row**. Otherwise every pass would regenerate identical images and reject them as duplicates; the run refuses to start and names the node.

### Limits

Every repeating run enforces hard limits so it cannot loop forever. Read the inline helper notes under the **Repeat** controls (or hover over **Max paid LLM calls**) for quick reminders while configuring, or open **`? Guide`** in the Runs header for an overview.

| Limit | What it controls |
|---|---|
| **Max passes** | Maximum number of passes the run may execute. |
| **Max images** | Maximum total images the run may generate, including rejected images. If a pass would exceed this limit, Crucible queues fewer rows split across short folders. A workflow that outputs multiple images per prompt can exceed this on the first pass. |
| **Max runtime (min)** | Active working time in minutes. Paused time and server downtime do not count. Checked before each costly stage, so a long **Generate** stage can run slightly over. |
| **Max paid LLM calls** | Shown only when a **billed** provider rewrites prompts or captions images. Counts every rewrite and caption request sent—including failed requests and calls from failed or canceled stages after resuming. When captioning uses a billed provider, this limit must be at least **Max images** so enough calls remain to caption every generated image. |

A provider counts as billed when **Billed provider (applies paid-call caps and token budgets)** is checked in **Settings → LLM Providers**. By default, remote URLs are billed and local URLs on this machine are not. Ollama and Crucible's built-in captioners are never billed.

When a limit is reached, the run stops generating new images, frees ComfyUI's VRAM, runs captioning and export, and reports which limit stopped it. If **Max paid LLM calls** cannot cover every image, Crucible captions as many as the remaining budget allows and reports how many were skipped. One in-flight call can go uncounted if Crucible is forcefully stopped while waiting for a response.

To continue a run that stopped at a limit, click **Raise limits and resume** under **Past runs** (see [Following a run](runs.md#following-a-run)). Increase the limit that stopped it (limits cannot be lowered) and click **Resume**. The run adds another pass for incomplete folders, captions only the newly generated images, and re-exports; usage so far still counts toward the raised limits.

## Giving up on a folder

If a folder gains no passing images for two passes in a row, the run skips it for the remaining passes and focuses on the other folders. This prevents prompts that never pass the gate from wasting passes. A folder that received no rows in a pass because **Max images** was split elsewhere is not skipped. The finished run lists every folder still below target and why.
