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

For the full catalogue of all 15 standalone actions (scoring, rejects, folder moves, duplicates, captioning, recaptioning, caption check, upscaling, Look for, labels, caption edits, custom content groups, and quality thresholds), see [Analyst Actions](analyst-actions.md).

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
| **Check captions** | Vision model picker listing providers with **Allow sending images to this provider** enabled and models that passed both **Check logprobs** and **Check vision**—or unchecked models (excluding failed/capped ones) when none has passed both checks yet, which Crucible checks automatically on start. Defaults to the model behind most existing answers (or the **`· recommended`** model), with the same external/paid warnings. |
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
