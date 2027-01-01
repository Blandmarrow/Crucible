# Dataset Analyst: Health and Notes

The **Health** page scans a dataset automatically—without calling an AI model—and flags common training issues: missing captions, low-resolution images, duplicates, stale scores, missing licenses, and more. Each finding shows how many images it affects, lets you inspect them, and links straight to the page that fixes it.

Three tabs organize the page: **Findings** (with the **Notes** panel beside it for standing preferences, past decisions, and open tasks), **Attributes** (structured dataset axes, cross-axis matrix, batch tagging, and quota solver—see [Dataset Attributes and Quota Solver](attributes.md)), and **Content Groups** (fast unsupervised CLIP clusters—see [Content groups](content-groups.md)). Click **`? Guide`** in the header anytime for a quick overview of the page.

The **Analyst** page pairs those findings and notes with an AI chat model you choose. The model helps prioritize fixes and proposes actions, but never changes your dataset on its own—standalone actions run only after you confirm them, and multi-step [Plan-and-Run](analyst-plan-and-run.md) plans run approved read-only steps and double-opt-in reversible edits only after you approve a Plan Card. See [Analyst Chat](analyst-chat.md). Health and Notes work independently without an LLM.

Open **Health** or **Analyst** from the sidebar under a dataset, or open either in a split pane.

## The goal, target resolution, and caption token limit

You can set three optional fields in **New Dataset** or **Edit** on the Datasets page, or directly in the Goal box on Health via **Edit**:

- **Goal**: What the dataset is for in your own words (for example, "SDXL style LoRA of watercolor landscapes"). Unlike the description, which usually notes where images came from, the [analyst chat](analyst-chat.md) reads your goal under **Name and goal** in **What gets sent**. Health reminds you when no goal is set.
- **Target resolution**: The training short-side size in pixels (64 to 16384; defaults to 1024 if blank). Used by the "Below the target resolution" finding. Shown on the Goal box even when using the default (`1024 px (default)`).
- **Caption token limit**: How many caption tokens your target model reads (16 to 4096; defaults to 77, CLIP's limit for SD 1.5 and SDXL). Raise this to 256 or 512 for T5-based models such as Flux and SD3. Shown on the Goal box even when using the default (`77 tokens (default)`), and used by "Captions over the token limit", the caption editor counter, the **Stats** token chart, and the analyst chat. Token counts use GPT-2 tokenization—close to CLIP, and an estimate for T5.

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
| Captions that may not match their images | Warning | A [caption check](caption-check.md) asked a vision model whether the caption matches the image and got a "no". Appears only after running a caption check; its Fix button opens **Captioning** in **Write captions** mode with **Scope** set to *Answered "no"* (including when Captioning is already open in split view) |
| Captions not checked against their images | Info | A caption check has run, but some captioned images remain unchecked or were edited since; its Fix button opens **Captioning** in **Check captions** mode |
| Captions with negative phrasing | Warning | A prose caption contains visual-absence wording (such as `"no visible architecture"` or `"there are no people"`), tag-style captions are skipped, and the image is not in a `rejects` folder; its Fix button opens **Captioning** in **Write captions** mode ([details](captioning.md#the-negative-phrasing-flag)) |
| Below the target resolution | Warning | Short side is below your target resolution (default 1024 px) |
| Rarely used aspect ratios | Info | 3 or more images fall into aspect-ratio buckets holding under 5% of the dataset each |
| Blurry, watermarked, AI artifacts | Warning | Quality flag is set and the image is not in a `rejects` folder |
| Noisy, flat, NSFW | Info | Quality flag is set and the image is not in a `rejects` folder |
| Duplicate groups | Warning | Scoring detected near-identical images |
| No aesthetic score, no technical scores | Info | The image has not been scored |
| Stale scores | Warning | The image was edited in place after scoring ([details](reading-scores.md)) |
| Stale attributes | Warning | Image pixels or an axis rubric changed since [attributes](attributes.md) were tagged (breaks down pixel-edited vs. rubric-changed counts; offers **Review in Gallery** and **Re-tag stale…**) |
| Style outliers | Info | A style similarity run exists and an image scores far below the rest |
| Images with no license recorded | Info | Neither the image nor the dataset specifies a license (use **Set a default license** to add one) |
| A tag in nearly every caption | Info | One tag appears in 90% or more of tag-style captions |
| Tags used only once | Info | With 20+ unique tags, some tags appear in only one caption |
| Tag-style and prose captions mixed | Info | The smaller caption style makes up at least 10% of all captions |

Quality flags follow the thresholds in [Settings](settings.md), and each finding displays the active threshold. Crucible never re-flags images automatically when you change a threshold, because flags control export exclusions and automated run gates. Instead, when blur, noise, uniformity, watermark, or NSFW flags were made with an earlier threshold, Health shows an **Out of date** banner (and marks affected finding cards) with **Re-flag from stored scores…**. Opening it previews exact before/after counts for that dataset before you confirm, offers a **Take a snapshot first** toggle when versioning is enabled, updates flags without re-running any models (running as a background job for large datasets when taking a snapshot), and skips stale-scored images as well as watermark flags set by detection. Duplicate groups still require re-running **Technical · OpenCV** scoring. Images inside any `rejects` folder (at any nesting depth) are excluded from the six quality-flag findings and from **Captions with negative phrasing**.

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

The **Notes** column on the right (or below findings in a narrow pane) has three tabs:

- **This dataset**: **Preferences** (standing rules such as "Trigger word zxc comes first"), **Decisions** (dated log of choices and why), and **Open items** (remaining work).
- **About me**: Shared across every dataset (for example, "I train SDXL LoRAs with kohya").
- **Docs**: Long-form reference documents attached to this dataset—either **dataset-private** docs or docs live-linked from the **Shared Library** (for example, training manuals, captioning rubrics, or style guides reused across datasets; editing a shared library doc updates every dataset linked to it).

Working with notes:

- Type in any section box and press **Enter** to add a note. Click a note to edit it, hover or focus a note to reorder it with the arrows or click **×** to remove it (an undo toast lets you restore a deletion).
- As your notes grow, the panel stays pinned beside Findings with its own internal scroll. Use the **Filter notes…** box to search by keyword, click the **All / Prefs / Decisions / Open** pills to jump straight to one section, collapse sections you do not need, click **Show more** to expand long notes, or hide finding dismissals under **Preferences**.
- The analyst chat can also propose note edits for you to accept one by one ([Suggested notes](analyst-suggestions.md#suggested-notes)).
- Notes stay short so they fit alongside findings in smaller models: defaults are 4,000 characters per dataset and 2,000 for **About me**, with a counter and bar above each tab. Once the dataset has a chat, the counter estimates context usage against the latest chat's model (for example, `≈ 2% of qwen's context`). Adjust both caps in Settings → [Analyst](llm-providers.md#analyst).

Working with docs:

- Upload or drag-and-drop `.md`, `.txt`, `.pdf`, `.yaml`, `.json`, `.csv`, or `.toml` files (up to 25 MB each; UTF-8, Windows-1252, and UTF-16 with BOM text files are decoded automatically), or paste text directly. PDF text is extracted on upload: PDFs with print or copy limits that open without a password are accepted, while password-protected and scanned/image-only PDFs are rejected. Click **Library…** to manage the **Shared Library** (you can also drop files directly onto the library dialog) and link or unlink docs for the current dataset.
- Attached docs do not count against the notes character limit. When **Notes** is on in [What gets sent](analyst-context.md), the analyst sees a compact index of attached doc titles, filenames, and summaries, and reads their content on demand with [lookup tools](analyst-tools.md). Reading attached docs requires a model with **tool support**; models without tool support see only the index under **Notes** and cannot open the full documents.
- Deleting a dataset deletes its notes and dataset-private docs, and unlinks any shared library docs without deleting them from the library. Neither notes nor attached docs are included in snapshots or duplicated datasets, though duplicating a dataset copies its goal, target resolution, and caption token limit.

## The analyst chat

For chat setup, model choices, privacy controls, and budgets, see [Analyst Chat](analyst-chat.md) and [What the Analyst Sees](analyst-context.md). For read-only lookups and reply links, see [Analyst Tools](analyst-tools.md); for proposed note edits, setting updates, and confirmation cards, see [Analyst Suggestions](analyst-suggestions.md) and [Analyst Actions](analyst-actions.md); for multi-step curation plans and fixed image sets, see [Plan-and-Run Auto Mode](analyst-plan-and-run.md).
