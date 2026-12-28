# Dataset Analyst: Health and Notes

The **Health** page scans a dataset automatically—without calling an AI model—and flags common training issues: missing captions, low-resolution images, duplicates, stale scores, missing licenses, and more. Each finding shows how many images it affects, lets you inspect them, and links straight to the page that fixes it.

Three tabs organize the page: **Findings** (with the **Notes** panel beside it for standing preferences, past decisions, and open tasks), **Attributes** (structured dataset axes, cross-axis matrix, batch tagging, and quota solver), and **Content Groups** (fast unsupervised CLIP clusters—see [Content groups](content-groups.md)). Click **`? Guide`** in the header anytime for a quick overview of the page.

The **Analyst** page pairs those findings and notes with an AI chat model you choose. The model helps prioritize fixes and proposes actions, but never changes your dataset on its own—standalone actions run only after you confirm them, and multi-step [Plan-and-Run](analyst-plan-and-run.md) plans run approved read-only steps and double-opt-in reversible edits only after you approve a Plan Card. See [Analyst Chat](analyst-chat.md). Health and Notes work independently without an LLM.

Open **Health** or **Analyst** from the sidebar under a dataset, or open either in a split pane.

## The goal, target resolution, and caption token limit

You can set three optional fields in **New Dataset** or **Edit** on the Datasets page, or directly in the Goal box on Health via **Edit**:

- **Goal**: What the dataset is for in your own words (for example, "SDXL style LoRA of watercolor landscapes"). Unlike the description, which usually notes where images came from, the [analyst chat](analyst-chat.md) reads your goal under **Name and goal** in **What gets sent**. Health reminds you when no goal is set.
- **Target resolution**: The training short-side size in pixels (64 to 16384; defaults to 1024 if blank). Used by the "Below the target resolution" finding.
- **Caption token limit**: How many caption tokens your target model reads (16 to 4096; defaults to 77, CLIP's limit for SD 1.5 and SDXL). Raise this to 256 or 512 for T5-based models such as Flux and SD3. Used by "Captions over the token limit", the caption editor counter, the **Stats** token chart, and the analyst chat. Token counts use GPT-2 tokenization—close to CLIP, and an estimate for T5.

## Reading the findings

Every finding has one of three severity levels:

- **Error**: Likely to break training.
- **Warning**: Likely to hurt training quality.
- **Info**: Useful context, often intentional.

The summary tiles at the top count findings by level. Click **Errors**, **Warnings**, or **Info** to filter to that level, and click again (or click **All findings**) to show everything. **Resolved** counts findings cleared since the last snapshot.

On the Datasets page, each dataset card shows a badge for its worst active level (errors over warnings; info-only shows no badge). Hover over the badge to see when counts last updated. Click **Check again** on the Health page to rebuild the report; the timestamp beside it shows when it was last generated.

Findings are grouped worst-first. Each card shows the affected count ("12 of 340 images") and up to three actions:

- **Fix button**: Opens the relevant page, such as **Captioning** or **Score images**.
- **Show images**: Opens a quick preview of the affected images, where you can inspect details or delete images.
- **Dismiss…**: Hides an intentional finding (see [Dismissing a finding](#dismissing-a-finding)).

Click a finding's title to expand its thresholds and click **Open in gallery** to load those images in the Gallery for batch selection. Opening from Health clears other gallery filters and adds a finding chip (or sets the matching filter); remove the chip to view all images again. If you already had gallery filters active, **Back to my filters** appears beside the chip so you can return to them in one click (see [Gallery](gallery.md#filtering-and-pinning)). A dismissed finding that reappears starts expanded so you can see why.

Crucible intentionally avoids a single numeric health score—what counts as healthy depends on your training goal.

### What it checks

Health checks images only; videos are excluded.

| Finding | Level | When it shows |
|---|---|---|
| No goal set | Info | The dataset has no goal |
| Small dataset | Info | Fewer than 20 images |
| Images with no caption | Warning | Any image has an empty caption |
| Very short captions | Info | A caption has 1 to 4 tokens |
| Captions over the token limit | Warning | A caption reaches the dataset's token limit (default 77, where CLIP truncates). If unset, the card explains how to raise it, and the analyst can suggest a limit |
| Captions that may not match their images | Warning | A caption check asked a vision model whether the caption matches the image and got a "no". Appears only after running a caption check |
| Captions not checked against their images | Info | A caption check has run, but some captioned images remain unchecked or were edited since |
| Below the target resolution | Warning | Short side is below your target resolution (default 1024 px) |
| Rarely used aspect ratios | Info | 3 or more images fall into aspect-ratio buckets holding under 5% of the dataset each |
| Blurry, watermarked, AI artifacts | Warning | Quality flag is set and the image is not in a `rejects` folder |
| Noisy, flat, NSFW | Info | Quality flag is set and the image is not in a `rejects` folder |
| Duplicate groups | Warning | Scoring detected near-identical images |
| No aesthetic score, no technical scores | Info | The image has not been scored |
| Stale scores | Warning | The image was edited in place after scoring ([details](reading-scores.md)) |
| Stale attributes | Warning | Image pixels or an axis rubric changed since attributes were tagged (breaks down pixel-edited vs. rubric-changed counts; offers **Open in gallery** and **Re-tag stale…**) |
| Style outliers | Info | A style similarity run exists and an image scores far below the rest |
| Images with no license recorded | Info | Neither the image nor the dataset specifies a license (use **Set a default license** to add one) |
| A tag in nearly every caption | Info | One tag appears in 90% or more of tag-style captions |
| Tags used only once | Info | With 20+ unique tags, some tags appear in only one caption |
| Tag-style and prose captions mixed | Info | The smaller caption style makes up at least 10% of all captions |

Quality flags follow the thresholds in [Settings](settings.md), and each finding displays the active threshold. Crucible never re-flags images automatically when you change a threshold, because flags control export exclusions and automated run gates. Instead, when blur, noise, uniformity, watermark, or NSFW flags were made with an earlier threshold, Health shows an **Out of date** banner (and marks affected finding cards) with **Re-flag from stored scores…**. Opening it previews exact before/after counts for that dataset before you confirm, offers a **Take a snapshot first** toggle when versioning is enabled, updates flags without re-running any models (running as a background job for large datasets when taking a snapshot), and skips stale-scored images as well as watermark flags set by detection. Duplicate groups still require re-running **Technical · OpenCV** scoring. Images inside any `rejects` folder (at any nesting depth) are excluded from the six quality-flag findings.

## Checking captions against images

Caption checking asks a vision model for each image: *"Does this image show: [caption]?"* and stores how strongly the model leans yes or no. A "no" flags a caption worth reviewing rather than guaranteed proof of a mistake (even the recommended model flags roughly 1% of good captions).

To run a check across your dataset, open **Captioning** and switch to **Check captions** (top right):

1. **Pick a provider.** Only providers with **Allow sending images in Analyst chat and Caption check** enabled appear here (see [LLM Providers](llm-providers.md#llm-providers)). This is on by default for servers on your machine and off for remote providers.
2. **Pick a model and click Check logprobs.** Caption checking reads **logprobs**—token probabilities that show how strongly the model leans toward "yes" or "no". Not every server returns them, so Crucible runs one quick test on a small image and saves the result per model. Passing models appear as buttons above the model field.
3. **Choose which images to check** under **Which images**:
   - **Unchecked or changed**: Captioned images never checked or edited since the last check.
   - **Selected**: Images currently selected in the Gallery. Captions with a current result are skipped unless you check **Ask again**.
   - **Answered "no"**: Only captions currently marked "no" (useful after fixing them).
   - **Re-check all**: Every captioned image.

   Subfolder, minimum aesthetic score, and skip-flag filters work the same way as in **Write captions**. Uncaptioned images are never checked.
4. **Click Check captions.** The right column shows how many captions will be checked, tracks estimated time remaining, and summarizes matches and mismatches when done—with a button to open non-matching images in the Gallery. A status line below shows the most recent run.

**Recommended model:** **Gemma 4 31B with thinking off**. When your server exposes it in that configuration, it appears with a **`· recommended`** badge. Other models that pass **Check logprobs** can run as well, though smaller models such as Gemma 4 12B tend to raise more false alarms.

Each image takes one short model call (two or three if an answer cuts off). Caption checks do not count against a chat's per-chat token budget, but on a billed provider they do count toward your daily billed token budget (without stopping the caption check itself—so a large billed check can use up the daily budget for Analyst Chat until tomorrow). The panel notes that each image is a paid call before you start.

On an image's detail page, the result appears below the caption (for example, `Caption check: no (−2.31)`, where values below zero lean no). Editing the caption or pixels marks the answer **stale**, so the next check asks again. In the Gallery, sorting by **Caption match ↑** puts the likeliest mismatches first (stale results still sort by their previous score).

You can also check smaller batches without opening the Captioning page:

- **From the Gallery**: Select images and click **Check captions** on the selection bar. It reuses your last-picked model (click **Change** to switch) and skips current answers unless you check **Ask again**.
- **From an image's detail page**: Click **Check this caption** (or **Check again**) beside the result. Save caption edits first, because the check reads the saved caption. If no model is configured yet, the button opens **Captioning** in **Check captions**.

The analyst chat can also suggest checking captions on a filter, numbered images, or the whole dataset at any time; the Health finding for unchecked or changed captions appears once a dataset has been checked at least once (see [Suggested actions](analyst-suggestions.md#suggested-actions)).

## Dismissing a finding

Some findings are intentional—for example, a trigger word in every caption or film grain in a scanned photo dataset. Click **Dismiss…**, enter a reason, and the finding moves into the collapsed **Dismissed** list at the bottom of the page.

Your reason is saved as a **Preference** in the dataset's notes so the analyst understands why it is intentional. By default, a dismissed finding reappears automatically if its count more than doubles. Check **Keep it dismissed even if it gets worse** to mark it **`(permanent)`**. To undo a dismissal, click **Restore** in the Dismissed list or delete the preference note.

## Compared with the last snapshot

Each snapshot on the **Versions** page records the dataset's findings at that point. Health compares the current report against the latest snapshot on your active branch:

- Changed counts show a delta such as `was 12`.
- The Goal box summarizes how many findings were resolved or got worse.
- Cleared findings appear under a resolved section below active findings.

Until you take a snapshot on the current branch, Health has no baseline to compare against. See [Dataset Versioning](versioning.md).

## Notes

The **Notes** column on the right (or below findings in a narrow pane) has two tabs:

- **This dataset**: **Preferences** (standing rules such as "Trigger word zxc comes first"), **Decisions** (dated log of choices and why), and **Open items** (remaining work).
- **About me**: Shared across every dataset (for example, "I train SDXL LoRAs with kohya").

Working with notes:

- Type in any section box and press **Enter** to add a note. Click a note to edit it, use the arrows to reorder, or click **×** to remove it (an undo toast lets you restore a deletion).
- The analyst chat can also propose note edits for you to accept one by one ([Suggested notes](analyst-suggestions.md#suggested-notes)).
- Notes stay short so they fit alongside findings in smaller models: defaults are 4,000 characters per dataset and 2,000 for **About me**, with a counter and bar above each tab. Once the dataset has a chat, the counter estimates context usage against the latest chat's model (for example, `≈ 2% of qwen's context`). Adjust both caps in Settings → [Analyst](llm-providers.md#analyst).
- Deleting a dataset deletes its notes. Notes are not included in snapshots or duplicated datasets, though duplicating a dataset copies its goal, target resolution, and caption token limit.

## Dataset attributes and quota solver

Switch to the **Attributes** tab on **Health** to define dataset-scoped enum axes (such as `subject_type` or `camera_angle`) inside three collapsible, scrollable panels:

- **Structured Axes (manual & bulk editing):** Search, filter (`All | Single | Multi | Has stale`), switch **Cards | Compact table**, click any stale count to review those images in Gallery, or click **Ask Analyst**. Once a dataset has at least one axis, [Image Detail](image-detail.md) shows the **Attributes** panel, [Gallery](gallery.md) adds the **Attributes** filter popover, removable attribute chips, amber **Stale (N)** toggle chip, and optional 1-line card tags, [Export](export.md) adds inline attribute filtering, and the Gallery selection bar's **Attributes** button activates (hidden or disabled on 0-axis datasets).
- **2D Cross-Axis Coverage Matrix & Quota solver:** Sticky-header matrix with **Swap**, **Quota target shading**, and **Shortfalls only** filters; click any cell to open those images in the Gallery. Click **Quota solver** (or ask the [Analyst chat](analyst-tools.md)) to build a balanced, deduplicated, visually diverse fixed image set with ranked runner-ups (stale tags count with a warning, and cap-blocked shortfalls are called out). Use the Gallery's Set Scope Popover for **Save as Label**, **Export this Set**, or switching **Keep / Runner-ups**.
- **Batch Tag & Calibration History:** Click **Batch tag** to tag across axes with any vision-checked LLM provider that has **Allow sending images in Analyst chat and Caption check** enabled (Settings → [LLM Providers](llm-providers.md#llm-providers) shows measured vision regimes). Active, calibration-ready, and paused runs stay pinned at the top while completed history folds behind **Show all**. Run a 30-image **Calibration** sample first, correct mistakes in the disagreement matrix, adjust rubrics if needed, and click **Promote to full** (both **Promote to full** and **Resume** preview remaining estimates and per-run token caps). Pixel or rubric edits mark affected AI tags stale so re-runs only tag missing or stale axes.

## The analyst chat

For chat setup, model choices, privacy controls, and budgets, see [Analyst Chat](analyst-chat.md) and [What the Analyst Sees](analyst-context.md). For read-only lookups and reply links, see [Analyst Tools](analyst-tools.md); for proposed note edits, setting updates, and actions, see [Analyst Suggestions](analyst-suggestions.md); for multi-step curation plans and fixed image sets, see [Plan-and-Run Auto Mode](analyst-plan-and-run.md).
