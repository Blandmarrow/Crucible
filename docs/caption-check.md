# Checking Captions Against Images

Caption checking asks a vision model for each image: *"Does this image show: [caption]?"* and stores how strongly the model leans yes or no. A "no" flags a caption worth reviewing rather than guaranteed proof of a mistake (even the recommended model flags roughly 1% of good captions).

Available from: the **Check captions** switch on the [Captioning](captioning.md) page, the [Gallery](gallery.md) selection bar, and [Image Detail](image-detail.md). For Health findings that track mismatched or unchecked captions, see [Dataset Analyst: Health and Notes](analyst.md); for provider setup and daily billed budgets, see [LLM Providers](llm-providers.md#llm-providers).

## Running a caption check

To run a check across your dataset, open **Captioning** and switch to **Check captions** (top right):

1. **Pick a provider.** Only providers with **Allow sending images to this provider** enabled appear here (see [LLM Providers](llm-providers.md#llm-providers)). This is on by default for servers on your machine and off for remote providers.
2. **Pick a model (running both checks beforehand is optional).** Unchecked models show *"Will check vision and logprobs automatically before starting."* and can start right away—Crucible automatically runs **Check vision** (verifies the model actually sees images at the provider's **Max image size**) and **Check logprobs** (verifies the server returns token probabilities so the model can lean "yes" or "no") when the job starts. If an automatic check fails or cannot finish (for example, unreachable server, timeout, or insufficient daily billed budget), the job fails immediately without checking any image. Models that failed a check stay blocked until you re-check or switch models; models capped at the 256 px vision fallback stay blocked until you lower **Max image size** in Settings → [LLM Providers](llm-providers.md#llm-providers), after which the next job re-checks automatically (or you can re-check manually beforehand). Passing models appear as quick-pick buttons above the model field.
3. **Choose which images to check** under **Which images**:
   - **Unchecked or changed**: Captioned images never checked or edited since the last check.
   - **Selected**: Images currently selected in the Gallery. Captions with a current result are skipped unless you check **Ask again**.
   - **Answered "no"**: Only captions currently marked "no" (useful after fixing them).
   - **Re-check all**: Every captioned image.

   Subfolder, minimum aesthetic score, and skip-flag filters work the same way as in **Write captions**. Uncaptioned images are never checked.
4. **Click Check captions.** The right column shows how many captions will be checked, tracks estimated time remaining, and summarizes matches and mismatches when done—with a button to open non-matching images in the Gallery. A status line below shows the most recent run.

## Recommended model and budgets

**Recommended model:** **Gemma 4 31B with thinking off**. When your server exposes it in that configuration, it appears with a **`· recommended`** badge. Other models that pass both **Check logprobs** and **Check vision** can run as well, though smaller models such as Gemma 4 12B tend to raise more false alarms.

Each image takes one short model call (two or three if an answer cuts off). Caption checks do not count against a chat's per-chat token budget, but on a billed provider they do count toward your daily billed token budget (once running, the caption check itself continues past the cap—so a large billed check can use up the daily budget for Analyst Chat until tomorrow—though an automatic first-use model check is refused before starting if the remaining daily budget cannot cover it). The panel notes that each image is a paid call before you start.

## Reading results and checking smaller batches

On an image's [detail page](image-detail.md), the result appears below the caption (for example, `Caption check: no (−2.31)`, where values below zero lean no). Editing the caption or pixels marks the answer **stale**, so the next check asks again. In the [Gallery](gallery.md#sorting), sorting by **Caption match ↑** puts the likeliest mismatches first (stale results still sort by their previous score).

To re-caption `"no"` results directly, switch to **Write captions → Scope → Answered "no"** (see [Scope and filters](captioning.md#scope-and-filters)), and optionally click the built-in **Verify & Prune** chip in the [Prompt Preset Manager](captioning.md#prompt-preset-manager) to strip unsupported claims from each existing caption.

You can also check smaller batches without opening the Captioning page:

- **From the Gallery**: Select images and click **Check captions** on the selection bar. It reuses your last-picked model (click **Change** to switch) and skips current answers unless you check **Ask again**.
- **From an image's detail page**: Click **Check this caption** (or **Check again**) beside the result. Save caption edits first, because the check reads the saved caption. If no model is configured yet, the button opens **Captioning** in **Check captions**.

The analyst chat can also suggest checking captions on a filter, numbered images, or the whole dataset at any time; the [Health](analyst.md#what-it-checks) finding for unchecked or changed captions appears once a dataset has been checked at least once (see [Analyst Actions](analyst-actions.md#available-actions)).
