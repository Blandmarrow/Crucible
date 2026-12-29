# Analyst Suggestions: Notes, Settings, and Actions

Alongside answering questions, [Analyst Chat](analyst-chat.md) can propose changes: edits to notes, updates to dataset settings, finding dismissals, and batch actions. Every suggestion appears beneath the reply as a card.

**Nothing changes until you click Accept or Confirm.** Every suggestion respects your [What gets sent](analyst-context.md#what-gets-sent) privacy settings—the analyst only suggests changes for data it is allowed to see. For multi-step curation workflows approved through a single Plan Card (with Tier 0 read-only steps and opt-in Tier 1 undoable edits), see [Plan-and-Run Auto Mode](analyst-plan-and-run.md). For background on Health findings and notes, see [Dataset Analyst: Health and Notes](analyst.md).

## Suggested notes

When you and the analyst agree on a rule, decision, or task, it can propose adding, editing, or removing notes. Each card shows the old text struck out and the new text below it.

- **Accept** applies the change, **Reject** sets it aside, and **Undo** reverses either (removing an added note, restoring an edited or deleted one).
- If you edit or delete a note manually after the reply arrives, pending cards show as out of date so they never overwrite your work. Cards you already accepted also hide **Undo** once you edit the note manually.
- A card proposing to remove a dismissal note warns that deleting it brings the Health finding back.
- If the analyst agrees on a point without creating note cards, click **Ask it to note this** under the latest reply. Deleting a chat keeps any notes you accepted.

## Suggested settings and dismissals

The analyst can also propose dataset-level changes as cards:

- **Goal** (requires **Name and goal** enabled): Sets or updates the dataset goal.
- **Target resolution** (requires **Numbers**): Updates the short-side pixel target checked by Health.
- **Caption token limit** (requires **Numbers**): Sets the token limit for your training model (for example, 512 for Flux instead of CLIP's 77) across Health, the caption editor, and **Stats**.
- **Default license** (requires **Numbers**): Picks a license from Crucible's list. The card shows how many images inherit the default; accepting updates them across the Gallery, **Stats**, and export credits. Custom license text is never sent—the analyst only sees `"Custom license"`.
- **Dismiss a finding** (requires **Numbers**): Dismisses a Health finding with a reason saved as a preference note, matching [manual dismissal](analyst.md#dismissing-a-finding). Dismissed findings return if their count more than doubles. To make a dismissal **`(permanent)`**, restore it on Health and dismiss it again with **Keep it dismissed even if it gets worse** checked. Re-dismissing a returned finding shows the previous reason it replaces.

These cards behave like suggested notes: old values appear struck out, **Undo** reverts accepted settings or restores previous dismissals, and manual edits mark pending cards out of date or hide **Undo** (changing the value back restores **Undo**).

## Suggested actions

When **Numbers** is enabled in [What gets sent](analyst-context.md#what-gets-sent), the analyst can propose batch actions for a Health finding, a filter it counted, images it referenced by number, or the whole dataset. Actions that edit labels or tags also require **Tags**; actions that edit caption text or trigger words require **Captions**; moving images to a folder requires **File names**; custom content-group actions require **Name and goal**. If a suggested action line cannot be used (for example, an unknown action name or a filter number the chat has not issued), Crucible shows the reason beneath the reply and includes it—along with the status and counts of earlier actions in the chat—on the next turn.

### Available actions

- **Score**: Runs scoring on Health findings (missing technical/aesthetic scores or **Stale scores**), or on any numbered filter, image set, numbered images, or the whole dataset. Finding cards run the checks the finding needs; filter/image/all cards let you tick any combination of Technical, Aesthetic, Watermark, NSFW, CLIP embeddings, and DINOv2 embeddings directly on the card (picking an aesthetic model when Aesthetic is ticked), and each ticked check scores every image in scope again rather than only unscored ones.
- **Move to rejects**: Files quality-flagged images (blurry, noisy, flat, watermarked, NSFW, or AI artifacts) — or any numbered filter, image set, or numbered images (never the whole dataset) — into `rejects/<subfolder>` and marks them as rejects (skipping images already in `rejects/`). No files move or are deleted on disk; rejects are excluded from exports, kept counts, and quality-flag Health findings, matching [automated runs](runs.md#the-gate), and moving an image back out of `rejects/` clears the reject flag.
- **Move to folder** (requires **File names**): Moves images from a finding, numbered filter, image set, numbered images, or the whole dataset into a gallery subfolder (creating it if needed) or back to the top level (`/`), skipping images already in that folder. Moves are database-only—no files move or are renamed on disk—and moving images out of `rejects/` clears their reject flags. Runs immediately without a snapshot; **Undo** returns every untouched image to its previous folder (and restores cleared reject flags if moving back into `rejects/`) while leaving any image you moved manually since right where you put it.
- **Delete duplicates**: Keeps one image per duplicate group—**Keep best** (highest aesthetic score; skips unscored or mixed-model groups) or **Keep first** (scan order)—matching [Duplicate Resolution](duplicates.md). Deletes duplicate files on disk and always takes a snapshot first.
- **Caption**: Captions uncaptioned images using the setup last saved on the [Captioning page](captioning.md) (style, prompt, and cleanup options; falls back to job defaults if unused; browser-stored Settings defaults are not used). Never overwrites existing captions, never renames files, and runs only the first step of a multi-step setup.
- **Recaption**: Captions or rewrites images (on a finding, numbered filter, image set, numbered images, or the whole dataset) using a custom multi-line prompt proposed by the analyst, including `{previous_caption}` to refine existing captions. Pick a prompt-taking model (JoyCaption, Ollama, or an OpenAI-compatible provider — models that ignore custom prompts are hidden). Overwrites existing captions without renaming files, defaults to prose post-processing unless the block sets `style:`, keeps your saved Captioning cleanup options, asks about taking a snapshot when pre-action snapshots are off, and defaults to a **5-image trial first** when more than 5 images match. Once the trial finishes, the card shows the captions written by the trial alongside thumbnails (marking any trial images that failed or were skipped, which stay in the remaining set) and offers **Run the rest** using the trial's settings. If **Run the rest** is cancelled or cannot start, the trial record stays on the card with the reason so you can try again.
- **Check captions**: Runs [caption checking](caption-check.md) on unchecked or modified images while keeping up-to-date answers — on the Health finding, or on any numbered filter, image set, numbered images, or the whole dataset (including datasets not checked yet). Uncaptioned images and images with a current answer are left out, and the card reports how many were skipped.
- **Upscale**: Upscales low-resolution, filtered, or numbered images using a model from the [Upscaling](editing.md#upscaling) folder. The card reports how many images would still fall short of target resolution per model. Defaults to **Replace the images** (choose **Add upscaled copies** to keep originals and leave the finding active). Outputs are downscaled so the short side never exceeds the dataset's target resolution (default 1024 px). When pre-action snapshots are off, replacement cards ask you to choose **Snapshot, then upscale** or **Upscale without a snapshot** (with versioning off, only the second appears, with a warning).
- **Look for**: Starts a [Look for](look-for.md) search from chat with a short phrase and optional exclusion on filtered, shown, or all images. Pick a vision model that passed both **Check logprobs** and **Check vision**, and choose whether to try 25 images first when over 25 match. Takes no snapshot because nothing changes. Once finished, the card shows the match count with **Open in gallery** and **Run the rest**, and the analyst can suggest labeling the matches.
- **Add or remove a label** (requires **Tags**): Adds a label to—or removes one from—the target images. Creating a new label shares it across all datasets (the card notes when a label will be created); removing affects only images that carry it. Runs immediately without a snapshot. **Undo** reverts unchanged images and deletes a newly created label if nothing else uses it.
- **Replace or delete text in captions** (requires **Captions**): Finds whole-word, case-sensitive matches (`cat` ignores `category` and `Cat`) and replaces or deletes them, cleaning up leftover commas on deletion. The card counts only captions that change and previews up to three before/after examples. Runs immediately without a snapshot; **Undo** restores every caption not edited manually since and reports how many were left untouched.
- **Add or remove a trigger word** (requires **Captions**): Places the trigger word at the start of each caption (moving it to the front if a tag-style caption already contains it), skipping uncaptioned images so Health still flags them. Removing deletes the word wherever it appears. Runs immediately without a snapshot, with **Undo** for unedited captions.
- **Merge one tag into another** (requires **Tags**): Replaces the first tag with the second in tag-style captions without duplicating it. Prose captions are left untouched (the card notes how many mention the tag). Runs immediately without a snapshot, with **Undo** for unedited captions.
- **Update custom content groups** (requires **Name and goal**): Proposes creating, editing, pausing, enabling, removing, or regrouping custom [Content groups](content-groups.md)—including match phrases, exclude phrases, numbered example images, Linked/Independent matching mode, and cutoff strictness—bundled into a single confirmation card. Untouched saved groups stay intact. Choose **Save & Regroup** or **Save only** (or **Regroup now** for a regroup-only card), or click **Edit groups…** to inspect or tweak them in the Content groups window. Runs immediately without a snapshot (nothing modifies image files). If saving succeeds but regrouping fails, the card reports a partial result with your saved groups kept and **Undo** still available. One-click **Undo** restores your previous saved custom groups first and then re-runs the prior active grouping (unless edited or regrouped manually since); if re-running the grouping fails, the restored saved groups stay in place and the card explains what happened.
- **Set quality threshold**: Proposes changing one of the five score-derived quality flag thresholds (`blur_threshold`, `noise_threshold`, `uniformity_threshold`, `watermark_threshold`, or `nsfw_threshold`). The card shows the exact before-and-after count it would flag in this dataset and warns that quality thresholds are shared across every dataset. Runs immediately without a snapshot and never alters stored flags on its own; once confirmed, **Undo** restores the previous value (unless changed since) and—when eligible scored images exist—**Re-flag this dataset…** opens the [Re-flag from stored scores](analyst.md#what-it-checks) dialog pre-selected for that check.

### What each action card shows

Before you confirm, each card previews:

- **Scope**: Current affected image count, thumbnail previews, and **Show images** (**Show all** for numbered images), or before/after caption diffs for caption edits. A custom content-group card counts changes rather than images, shows example thumbnails only, and has no **Show images** button; a quality-threshold card shows before/after flag counts and a global-setting warning with no thumbnails or **Show images** button.
- **Checks and side effects**: Which models load (technical scoring also re-checks duplicates dataset-wide), destination folders for rejects, warnings for duplicate groups containing video frames (held shots can look identical), or images edited since duplicates were detected.
- **Blockers**: Reasons an action cannot run right now—versioning disabled, dataset busy, changed image count, or a duplicate group missing its kept image (re-run technical scoring to rebuild duplicate groups).
- **Required choices** when applicable:

| Action | Choices and warnings shown on the card |
|---|---|
| **Score** | On filter/image/all cards: checkboxes for Technical, Aesthetic, Watermark, NSFW, CLIP embeddings, and DINOv2 embeddings (none pre-ticked, with a note showing what the scope is missing). Whenever Aesthetic runs (including finding cards): model picker, defaulting to the scope's majority model when already scored. |
| **Delete duplicates** | **Keep best** vs. **Keep first**, showing how many files each choice deletes. |
| **Caption** | Model picker starting on the last-used Captioning model (lists local models, WD14 taggers, running Ollama models, and each provider's default model), active style, and warnings when a provider sends images off your machine or charges per image. |
| **Recaption** | Full read-only multi-line prompt preview, prompt-taking model picker (JoyCaption, Ollama, and OpenAI-compatible providers, with external/paid warnings), **Try on 5 images first** vs. **All N images at once** when over 5 match, and two snapshot buttons when pre-action snapshots are off. |
| **Check captions** | Vision model picker listing providers with **Allow sending images to this provider** enabled and models that passed both **Check logprobs** and **Check vision**. Defaults to the model behind most existing answers (or the **`· recommended`** model), with the same external/paid warnings. |
| **Update custom content groups** | **Save & Regroup** (default) vs. **Save only** (falls back to **Save only** when all groups are paused/removed, no CLIP vectors exist, or CLIP text encoding is unavailable for phrase groups); a `regroup`-only card offers **Regroup now** alone. |

### Snapshots, confirming, and undoing

By default, **Take a snapshot before each action** is on in Settings → [Analyst](llm-providers.md#analyst), which requires versioning enabled ([Settings → Versioning](settings.md#versioning)). Turn that setting off to run actions without snapshots (and with versioning off). **Delete duplicates** always requires a snapshot, while standalone folder moves, label edits, caption edits, custom content-group updates, quality threshold updates, and **Look for** never take one (inside a [Plan-and-Run](analyst-plan-and-run.md) plan, however, label, caption, and folder-move Tier 1 steps share one pre-plan snapshot before the first image edit when this setting and Versioning are on).

Each card states whether a snapshot will be taken before you confirm. If the setting changes after the card appears, **Confirm** is blocked until you review the updated state.

When you click **Confirm**:

- Crucible takes a snapshot if configured (labeled **Analyst action** on the **Versions** page) and runs the action or starts the background job.
- Cards track background jobs live, reporting failed image counts (for example, if a provider goes down) and caption-check mismatch totals (such as `3 of 40 captions may not match`).
- Locked duplicate files that cannot be deleted are kept and counted on the card.
- Stopping an action's job from the top bar before it modifies anything leaves files untouched and cancels follow-up jobs; any snapshot already taken is kept.
- Snapshot-backed actions do not have an in-chat Undo button—click the card's snapshot link to open **Versions** beside the chat and restore it there ([Versioning](versioning.md)). Actions run without a snapshot note that there is nothing to restore.

Safety checks on pending cards:

- If affected images change before you confirm, Crucible blocks **Confirm** and updates the count so you can review and confirm again.
- If a finding is fixed, dismissed, or disappears, its card shows as out of date.
- **Reject** sets a card aside, and **Undo** brings a rejected card back. Older cards remain confirmable because counts are re-verified first.
- Scoring, captioning, and caption-check actions cannot be confirmed twice for the same finding, filter, images, or whole dataset while a job is queued or running—preventing duplicate runs and accidental double billing. Once the first job finishes, you can confirm again if work remains.
