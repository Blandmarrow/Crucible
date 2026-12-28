# Analyst Chat

The **Analyst** page gives you an AI chat scoped to one dataset. The model reads the dataset's health findings, your goal, and your notes, helps prioritize fixes, and proposes concrete next steps. It never modifies your dataset on its own: every [suggested action](analyst-suggestions.md#suggested-actions) runs only after you click **Confirm** (snapshot-backed actions take a snapshot first unless you disable snapshots, while label, caption, Look for, and custom content-group actions never take one).

The findings and notes it reads live on the Health page ([Dataset Analyst: Health and Notes](analyst.md)). Click **`? Guide`** in the header anytime for a quick page summary.

To use Analyst Chat, add a local LLM server (such as LM Studio) or a hosted API in Settings → [LLM Providers](llm-providers.md#llm-providers).

## Starting and managing chats

To keep the chat open alongside your workspace, click the panel button beside **Analyst** in the sidebar or click **Ask the analyst** on the Health page. The chat opens in [split view](workspace.md#split-view); navigating in the sidebar updates the other pane and keeps the chat visible. Clicking **Ask the analyst** again reuses the open chat. Each pane remembers its active chat across reloads.

- Click **Start a chat** on the Analyst page (or **New chat** beside the dataset's chat list) to begin.
- Pick a provider and model at the top of the chat. Leaving the model blank uses the provider's default model.
- Your first message names the chat; click the title anytime to rename it.
- To delete a chat, open it and click the **trash icon** at the right of the header. Messages are deleted permanently, while any notes accepted from the chat stay.

Type in the bottom box and press **Enter** to send (**Shift+Enter** adds a new line). Replies stream as they generate. Click **Stop** to halt early and keep what has arrived. Leaving the page or reloading does not cancel an in-flight reply—it finishes in the background and appears when you return.

## Related findings and formatting

Under each reply, **Related findings** shows up to six finding cards with the same **Show images**, **Open in gallery**, and fix buttons as the Health page. Clicking those buttons opens the target page beside the chat so the conversation stays visible.

Crucible selects these cards itself—starting with findings mentioned in the reply—so buttons work reliably even if a model formats mentions loosely. Real finding names mentioned in reply text appear as small badges; invented names stay plain text and never create fake buttons. Likewise, image and filter numbers (`[[image:N]]`, `[[filter:N]]`) only turn into clickable links when the chat had already issued them by the time that reply finished; if a model cites an unissued number, Crucible leaves it unlinked, notes it under the reply, and tells the analyst on the next turn. Earlier replies that used tools also carry a compact one-line summary of the tools, filter numbers, and counts they returned so follow-up turns do not need to repeat lookups.

Replies support headings, lists, tables, and links. External images in markdown replies are never loaded, so image URLs cannot leak data.

## What the analyst sees

Click **What gets sent** at the top of a chat to inspect the exact payload for your next message and choose which data categories the chat may share. Privacy controls, context limits, and token budgets are covered in [What the Analyst Sees](analyst-context.md); read-only tool lookups and clickable image/filter references are in [Analyst Tools](analyst-tools.md).

## Choosing a model

Any OpenAI-compatible chat model—local or hosted—can be used with Analyst Chat. Models vary in how reliably they call tools, emit suggestion cards, and inspect images, so use Crucible's built-in **Check tool support** and **Check vision** buttons to test whichever model you already run. Local models down to 12B have been tested; smaller models may still work for basic chat, but have not been tested across the full feature set.

Setup tips that apply to any model:

- **Tool support**: Labeling images from a filter or custom selection requires [tools](analyst-tools.md), which Crucible enables after the model passes **Check tool support**. Without tools, the analyst can only label images belonging to a Health finding.
- **Local context window**: Load local models with at least a **32,000-token** context window. Up to **64,000** preserves more history in long chats—only go that high if it fits inside your GPU's VRAM, since spilling to system RAM slows every reply drastically.
- **Max tokens for reasoning models**: Models that reason before answering spend thinking tokens out of **Max tokens**. Set a generous limit (16,000 works well for reasoning models).
- **Unexpected or missing cards**: A model may occasionally propose an action you did not ask for—because nothing runs until you click **Confirm**, simply click **Reject** and continue. Conversely, if a model describes an action or asks *"Would you like me to…?"* instead of showing a card, reply yes to trigger it.

### Models tested during development

The models below were tested against Crucible's automated chat suite (covering tool lookups, note and setting proposals, suggested actions, Look For, visual search, custom content-group actions, and image inspection). This is **not** a required or exhaustive list—other current local and hosted models of comparable capability should work as well.

| Model | Tested with | Observed notes |
|---|---|---|
| **Qwen 4 35B-A3B** (Q8 8-bit quantization) | Local (Strata, 32k context) | Passed tool, action, and vision checks consistently across repeated runs. |
| **Qwen 3.8 27B** (Q4_K_XL) | Local (LM Studio, 32k context) | Passed tool, action, and vision checks consistently across repeated runs. |
| **Qwen 3.8 Flash** (IQ4_XS) | Local (Strata, 64k context) | Passed tool, action, and vision checks consistently across repeated runs. |
| **Gemma 4 12B** (`gemma-4-12b-qat`) | Local (LM Studio, 64k context) | Smallest local model tested. Concise replies; occasionally asks *"Would you like me to…?"* before creating an action card (reply yes to trigger it). Handles normal dataset photos well, though it sometimes labels bright white as light gray. |
| **Gemini 2.5 Flash** | Hosted (OpenAI-compatible endpoint) | Passed tool and vision checks. Occasionally describes an action or asks to confirm in text rather than emitting a card—reply to prompt the card. |

## Showing the analyst images

You can attach up to **8 images** to a message:

- Select up to 8 images in the Gallery and click **Ask the analyst** on the selection bar.
- Click **Ask the analyst** on an image's detail page.
- With the chat open beside the Gallery, drag image cards directly onto the chat (dragging a selected card brings the entire selection). A chat for a different dataset rejects dropped images.

Attached thumbnails wait above the message box; click **×** to remove one. When you send your question, the analyst refers to attached images as clickable links ("image 3"). Images are transmitted once—later messages remind the analyst they were attached earlier without re-uploading them.

Images are transmitted only when all three conditions are met ([details](analyst-context.md)):

1. The chat's **Images** toggle is enabled in **What gets sent**.
2. The provider's **Allow sending images in Analyst chat and Caption check** option is enabled.
3. The model has passed **Check vision**.

If any condition is off, the message box explains why. The analyst still receives the image numbers so it can look up non-visual metadata or suggest labels.

When image access is enabled and the model has also passed **Check tool support**, the analyst can fetch images on its own—either by image number, a sample from a finding, filter, or the whole dataset, or in a chosen order, such as video frames in time order. It views up to your configured per-reply image limit in Settings → [Analyst](llm-providers.md#analyst) (default **16 per reply** on local providers, **8 per reply** on billed providers; one lookup can request up to the full remaining allowance), for that reply only, and fewer when the model's context size is known and has less room left (reserving at most 8 images up front and up to 4,000 tokens of **Max tokens** for the reply). The tool call header above the reply lists which images it viewed; click any thumbnail to open it.

## Attaching a gallery filter

You can also send your current Gallery filter to the chat instead of attaching individual images:

- Set any filters in the Gallery and click **Ask the analyst** on the filter row. The filter attaches as a removable chip above the message box and opens the chat beside the Gallery.
- When you send your message, Crucible numbers the filter (like `[[filter:1]]`), includes its description and live match count in your message, and shows a clickable link chip inside your message bubble that reopens that exact filter in the Gallery.
- If the filter mentions text from a privacy category currently turned off in this chat (for example, a subfolder name when **File names** is off), both the chip and **What gets sent** warn you before sending. Remove the chip if you do not want to share it.
- If a content group referenced by an older filter chip was later replaced by a regroup, the chip marks itself as replaced instead of opening an unfiltered gallery.

## Live filters vs. fixed image sets

Clickable `[[filter:N]]` chips in chat replies come in two kinds:

- **Live filters** (from `count_images` or a Health finding) apply normal Gallery filter controls and update automatically as you edit captions, scores, folders, or labels.
- **Fixed image sets** (from an analyst CLIP visual search, near-duplicate search, combined set builder, or [quota solver](analyst.md#dataset-attributes-and-quota-solver)—whether run in chat via `solve_quota` or on the **Health → Attributes** page) save the exact images that matched when the tool ran. Their chip starts with **fixed set:** and describes how the set was built in Crucible's own words.
  - The analyst can combine earlier `[[filter:N]]` links with AND (`all_of`), OR (`any_of`), and NOT (`none_of`), rank by 1–3 scores (averaged by percentile) or shuffle randomly, and keep the top count or percentage overall or per folder, video, label, or content group. When a simple AND fits in one Gallery filter, Crucible returns a live filter instead of a fixed set. Excluding a Look For run—directly or through a fixed set built from Look For runs—keeps only images that answered the opposite (**no** when excluding matches, **yes** when excluding non-matches) and leaves unanswered images out. Images missing a requested ranking score, or with no source video, label, or active content group when slicing per group, are left out and counted. Because an image can carry multiple labels or belong to multiple independent content groups, taking the top N from each group can leave a group with more than N images in the combined set.
  - Clicking a fixed-set chip opens all matching images in the Gallery beside the chat with a removable chip on the filter row, alongside one-click **Save as Label** and **Export this Set** buttons. Normal Gallery filters (Captions, Search, Scores, Subfolders, Labels, Attributes, and so on) narrow the set further.
  - Narrowing a fixed set with extra filter conditions (in chat or a link) creates a **live filter over a fixed set**: the set's own members stay fixed, while the extra conditions update live as images change. Tool results and chip tooltips say which kind a link is.
  - The analyst can inspect more images from the set, narrow it with additional filters, or suggest confirmed actions (such as adding a label) across the entire set.
  - Deleting a chat removes fixed sets created in that chat. Standalone quota sets made on the **Health → Attributes** page are not tied to a chat and survive deleting a chat (they stay until the dataset is deleted). Any chat or Gallery chip pointing to a deleted set marks itself as **gone** and matches zero images instead of falling back to the whole dataset.

## Suggested notes and actions

Replies can attach cards proposing note edits, a new goal, target resolution, caption token limit, default license, finding dismissal, or dataset action. Nothing changes until you click **Accept** or **Confirm** → [Analyst Suggestions](analyst-suggestions.md).

## Plan-and-Run Auto Mode

When your chat uses a model that has passed **Check tool support**, you can give the analyst a multi-step curation goal—for example, creating attribute axes, batch-tagging a large dataset, solving a balanced quota set, visually auditing the selected images, and backfilling dropped outliers. The analyst drafts a validated plan and attaches a **Plan Card** beneath its reply. Nothing starts until you click **Approve & Run**.

- **Three safety tiers**:
  - **Tier 0 (Read-only scans & derived sets)**: Scoring, creating new attribute axes, batch attribute tagging, near-duplicate search, quota solving, visual audits, quota backfill, and fixed image sets run automatically once you approve the Plan Card.
  - **Tier 1 (Reversible edits — opt-in, off by default)**: Applying labels, moving images to folders, caption text/trigger-word edits, merging tags, and setting thresholds require **both** enabling **Allow plans to auto-run reversible edits** in Settings → [Analyst](llm-providers.md#analyst) **and** ticking the unchecked confirmation checkbox on the Plan Card. Crucible takes one pre-plan snapshot (when versioning and action snapshots are on) before the first image edit and keeps per-step **Undo** right on the Plan Card.
  - **Tier 2 (Destructive or generative edits)**: Deleting duplicates, moving to rejects, upscaling, captioning, recaptioning, and exporting never auto-run inside a plan. After a plan finishes, the analyst can still propose them as normal manual [action cards](analyst-suggestions.md#suggested-actions).
- **Calibration review on large datasets**: When an attribute-tagging step covers more than 60 images, the plan tags a 30-image calibration sample first, projects quota feasibility onto the full pool, and pauses with a **Review Calibration** button so you can inspect or correct the sample before clicking **Approve & Run Full**.
- **Visual audit review & backfill**: Completed visual audit steps include a **Review Audit** button showing per-image thumbnails, `keep` / `drop` / `flag_retag` badges, 1-line reasons, and click-to-override controls. Any following `backfill_quota` step emits a new immutable child set so earlier `[[filter:N]]` chips never change retroactively.
- **Pausing, budgets, and dataset lock**: While a plan is running, Crucible locks the dataset against conflicting edits (`"Dataset is busy"`). Click **Pause** or **Cancel** anytime to release the lock. If a plan hits its per-plan or daily token cap (`Budget cap reached`), raise or clear the cap directly on the Plan Card and click **Resume** without re-running completed steps.

## When a reply goes wrong

- **Cut off at Max tokens**: The reply hit the provider's **Max tokens** limit. Reasoning models spend thinking tokens from this same budget (for example, Gemini 2.5 Flash can get cut short at 1,024 where 2,048 succeeds). Raise **Max tokens** in Settings → [LLM Providers](llm-providers.md#llm-providers).
- **Cut off when the context filled up**: Output stopped well before **Max tokens** because the model ran out of context window. Raising **Max tokens** will not help—start a new chat or turn off categories in **What gets sent**.
- **Cut off before Max tokens, well inside the context**: The server's own output cap stopped generation. Check your server configuration or the model's maximum output limit.
- **Too big for the model's context**: The provider rejected the request as too large (Crucible reports the sizes when known). Start a new chat or disable categories in **What gets sent**.
- **The provider went quiet**: The reply stalled for 1 minute, or never started within the provider's **Timeout** (default 300 seconds, and never less than 3 minutes here), so Crucible stopped waiting and kept what was received. For a slow local model, raise **Timeout** in Settings → [LLM Providers](llm-providers.md#llm-providers).
- **Provider error**: Errors such as rate limits or an invalid API key appear beneath the message. Retry or check your provider settings.
- **Stopped by a budget**: A reply using tool lookups stops before its next step if that step could exceed a token budget. Everything written so far is kept.
- **Waiting for another LLM request to finish…**: Another chat or background job (such as captioning or Look for) is currently using the provider's request slot. Your reply moves ahead of queued background items and starts as soon as the in-flight request finishes; the notice stays visible if you reload the page.
- **Temporarily unloaded while another job is using the GPU**: When **Local GPU Handoff** is on and ComfyUI, JoyCaption, SAM 3, or another local ML model has unloaded your local Strata server, new sends are refused (`HTTP 409`) naming the active job, and a running multi-step reply stops before its next step so Strata does not reload into a full GPU. Wait for the job to finish or switch the chat to another provider.
- **Kept asking for tools**: The model hit the lookup limit without writing a final answer, even after being told to stop looking things up. Rephrase with a narrower question.
- **Wrote only a raw tool call**: The model typed a lookup as plain text instead of running it, so Crucible removed it and nothing was left to show. Send the question again.
