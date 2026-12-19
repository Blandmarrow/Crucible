# ComfyUI Blueprints

A **blueprint** describes an entire dataset once (*"these characters, in these places, alone and in pairs, ten images each"*) and expands it into a ComfyUI queue with one folder per combination. You define the structure; Crucible generates every combination and prompt so each character is described consistently in every image.

Open the **Blueprint** tab inside any plan on the ComfyUI page. For workflow setup, pins, and running jobs, see [ComfyUI Generation](comfyui.md). **Apply** requires one pinned parameter marked as **★ the prompt**.

## Layout

- **Editors on the left, Preview on the right.** The **Preview** panel stays visible as you scroll, with **Apply**, **Top up**, and **Rewrite** at the top and its own scrollable folder list.
- **Narrow windows or split panes** move **Preview** below the editors and pin its action buttons to the bottom of the page.
- **The plan name, tabs, and Run bar** remain pinned at the top on this tab too.
- **Axes, Variations, and Scenarios collapse.** Click any section title to collapse or expand it. Its **+ Add** button stays visible and opens the section when clicked.
- **The bar above the editors** jumps to a section, collapses or expands all sections, and holds **Draft from a description…** and **Copy from plan…**. Open/collapsed states are remembered per plan in your browser.

## The three parts

**Axes** define what your dataset varies over, such as *character* or *biome*. Each axis contains entities with two fields:

- **Label** (such as *Iron Knight*) — used as a folder name, so it must include at least one letter or digit.
- **Descriptor** (such as *a tall knight in blackened plate, red sash*) — inserted verbatim into every prompt naming that entity. Write it to stand alone; a blank descriptor falls back to the label.

**Variations** are interchangeable prompt modifiers that change the shot without changing who or where—for example, *camera* (`low angle`, `wide shot`, `close-up`) or *time* (`dawn`, `dusk`). Enter one option per line.

**Scenarios** combine axes into folders:

| Field | What it does |
|---|---|
| **Combine** | Axes used by this scenario. Setting **Take** to 2 or more on an axis builds groups of distinct entities (pairs, trios), never pairing an entity with itself. |
| **Mode** | **Every combination** builds all combinations. **Sample** picks a reproducible random subset of the size set in **Folders**. |
| **Images per folder** | Target number of images for each folder. |
| **Folder path** | Output path template such as `{biome}/{character}`. Leave blank for one folder level per axis in combination order. Pairs format as `iron_knight_and_salt_witch`. |
| **Prompt template** | Template such as `{character}, standing in {biome}, {camera}, {time}`. Leave blank to list every axis followed by one piece from every variation. |
| **Rewrite into prose (LLM)** | Off by default. Check it to have an LLM turn this scenario's prompts into sentences before running (see [Rewriting prompts into prose](#rewriting-prompts-into-prose)). |

In templates, `{axis}` inserts the entity's descriptor, `{axis.label}` inserts its label, and `{variation}` inserts one line from that variation. Each folder steps through variation combinations so its prompts differ. If a folder needs more images than available variation combinations, **Preview** warns that prompts will repeat (images still differ because each run uses its own seed).

Axis and variation names use letters, digits, and `_` (for example, `main_character`). Edits save automatically as you type.

## Copying a blueprint from another plan

Click **Copy from plan…** above the editors to copy another plan's blueprint from this dataset or any other. Pick the dataset and plan; the dialog shows its axis, variation, and scenario counts. Clicking **Copy blueprint** (or **Replace blueprint** if this plan already has one) copies its axes, variations, scenarios, and sampling seed so sampled folders match. No queue rows are written until you click **Apply**, and the source plan is untouched. Disabled while this plan is running.

To copy a workflow instead, use **Copy from plan…** on the **Workflow & Pins** tab → [details](comfyui.md#loading-a-workflow).

## Drafting a blueprint from a description

Click **Draft from a description…** to ask an LLM to design the blueprint. Describe your dataset in a sentence or two (for example, *"a medieval set: six characters, each in four biomes, alone and in pairs, ten images each"*), pick a provider from **Settings → LLM Providers** → [details](llm-providers.md), and click **Draft**.

The model invents entities, descriptors, variations, and scenarios while Crucible computes the combinations. It follows the **Instructions** saved in the plan's **Generate prompts** dialog (such as tags vs. prose) without modifying them.

- **Runs in the background:** You can close the dialog or leave the page; a notification announces when the draft is ready.
- **Review before replacing:** If the dialog is open, it displays every entity, variation, scenario template, folder and row count, errors, and sample prompts. If you closed it, a green banner appears above the editors—click **Review…** to open the same view.
- **Nothing changes until you confirm:** In the review modal, click **Use it** when the blueprint is empty or **Replace my blueprint** when one already exists (on the green banner, **Use it** prompts to confirm before replacing), then edit normally. Click **Discard** to drop the draft, or **Draft again…** to revise your description.
- Drafting never adds queue rows—only **Apply** does.

## Preview and Apply

**Preview** updates live as you edit and displays:

- Total folders the blueprint creates and total new rows **Apply** will add.
- Each folder's target, existing images (**Kept**), queued rows (**Open**), and rows to add. Click any of the first 20 folders to inspect sample prompts.
- **Red errors** that block **Apply**, such as unknown placeholders, duplicate folder paths across scenarios, or labels without letters or digits.
- **Warnings**, such as repeating prompts.

Click **Apply** to add only the rows each folder still needs (with folders pre-assigned), then switch to **Rows** to run them. **Apply** is safe to repeat—folders that already have enough images or waiting rows receive no extra rows.

- **Images are what count:** A workflow producing four images per row needs one-quarter as many rows. Deleting images from the gallery makes a folder short again so **Apply** refills it.
- **Pending and failed rows count as future images,** preventing accidental doubles if you press **Apply** before running.
- **Large expansions require confirmation:** Adding more than 2,000 rows at once requires checking **Allow a larger expansion (up to 20,000 rows)**.
- **Stale check:** If the blueprint changed in another tab while you reviewed it, **Apply** refuses and refreshes the preview so you only add what you reviewed.
- The **Blueprint** tab is read-only while the plan is running.

## Top up

**Top up** refills every short folder in one click: it adds missing rows, resets failed rows to pending, and starts generating using the **Run** bar's **Base folder** and **Prompt as caption** settings. Progress appears in the top bar like any other run.

**Preview** shows how many images each folder is **Short** (and the total). A folder becomes short when it has fewer counting images than its target—for example, after you delete unwanted images in the gallery. Images flagged as duplicates or **Gate-rejected** by an automated run do not count either.

If past images in a folder were deleted or rejected, **Top up** uses that folder's **keep rate** (the share of generated images that still count) to add extra rows automatically. For example, if a folder kept only 1 of its 2 generated images, **Top up** queues 2 rows to replace 1 missing image.

Pressing **Top up** when every folder is full does nothing, so it is always safe after curating.

To continue automatically from **Top up** into scoring, captioning, and export—or to repeat until every folder is full—start a run on the **Runs** page. While an automated run on the plan is running or paused, **Apply** and **Top up** are blocked. See [Automated Runs](runs.md) and [Repeating a run](repeating-runs.md).

If a scenario has **Rewrite into prose (LLM)** checked and still has unrewritten rows, **Top up** adds missing rows and stops so raw templates are never generated by mistake. Click **Rewrite**, then run **Top up** again.

## Rewriting prompts into prose

Template prompts read like tag lists. For models that prefer natural sentences, check **Rewrite into prose (LLM)** on a scenario, click **Apply**, and then click **Rewrite N prompts** in **Preview**. An LLM rewrites each folder's prompts into sentences that keep every detail and describe each character consistently. The button appears beside **Apply** and **Top up** only when prompts need rewriting, and stays grayed out until you click **Apply** because only queued rows can be rewritten.

- **Provider and model:** Starts from the plan's **Generate prompts** provider and follows its saved **Instructions** without changing them.
- **Batch size and Temperature:** Batch size (`1`–`10`, default `5`) sets how many prompts go in one call. Higher temperature (default `0.7`) increases wording variety.
- **Upfront estimate:** Shows prompt count, folder count, and maximum LLM calls before starting, and never exceeds that call count.
- **Background progress:** Runs one folder at a time and saves each batch as it completes. Stop anytime and keep finished batches.
- **Safe failures:** If a folder fails, its template prompts stay intact while remaining folders continue. Click **Rewrite** later to retry the rest.
- **Preserves manual edits:** Never overwrites prompts you edited manually or rows that already ran. Queue prompts lock while rewriting runs so edits cannot collide with incoming rewrites.
- **Scenario scope:** Rewrites only the scenarios shown in the dialog. Checking another scenario while a rewrite is running applies on the next rewrite, not the current one. Renamed scenarios require **Apply** first.

Preview totals show how many prompts await rewriting and the maximum LLM calls required.

## Changing a blueprint after applying it

Folders are tracked by path. Renaming an entity label or changing a folder path creates new folders, and the old folders' rows become unlinked from the blueprint: **Preview** notes `"N rows (M images) belong to folders this blueprint no longer makes"`, and they no longer count toward any target. Reverting the name safely reconnects existing rows and images.

Check **Delete their N pending rows** on that notice to remove unlinked pending rows the next time you click **Apply** or **Top up**. Completed rows and imported images are never deleted; clean them up manually if desired.

Renaming an axis or variation automatically updates every scenario using it.

**New sampling seed** changes which combinations a **Sample** scenario picks and how templates walk variations. Use it before applying, not after.
