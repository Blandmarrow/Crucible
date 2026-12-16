# AI Captioning

Batch-caption any selection of images from the Captioning page. Which model to pick and what each one does is in [Caption models](caption-models.md).

Captions can also be **imported** rather than generated: from `.txt` sidecars during a folder import, via the per-dataset "Import captions" folder dialog, or by dragging a `.txt` file onto an image — see [Getting images in](datasets.md#getting-images-in).

## The Captioning page

The page has two modes, picked with the switch at the top right:

- **Write captions** runs a caption job over many images.
- **Check captions** asks a vision model whether each caption describes its image. See
  [Checking captions against images](analyst.md#checking-captions-against-images).

The page opens in the mode you used last.

The settings sit in sections on the left. Click a section's title to fold it away. A folded
section shows one line saying what it is set to, and it stays folded the next time you
come. Write mode has six sections:

- **Model and prompt**: the model, its style and the prompt. Your saved prompt presets sit
  as chips right above the prompt box. Click one to load its prompt and style.
- **Which images**: see [Scope and filters](#scope-and-filters).
- **Existing captions**: see [Delimiter mode](#delimiter-mode).
- **Post-processing**: see [Post-processing options](#post-processing-options).
- **More**: target resolution, the WD14 tag threshold and Florence-2 object detection.
  The last two are greyed out unless the picked model uses them.
- **Pipeline**: more steps that run after the first. See [Caption Pipeline](#caption-pipeline).

The column on the right says how many images **Run captioning** will caption. It is counted the same way
the job counts, so it changes as you change the scope, the filters or **Existing
captions**. Below it are the job label, **Run captioning** (**Run Pipeline (N steps)** when the pipeline has steps), the live progress of the current job, and
a line about the last caption run on this dataset. The column stays in view as you scroll
the settings. In a narrow window or pane it moves above them.

## Your setup is remembered

The page remembers your model, prompts, options and pipeline steps as you change them. They are saved in the app rather than your browser, so they are the same in every browser and survive clearing browser data. **Reset to defaults** clears them. The subfolder and quality filters are still remembered per dataset in each browser, and both modes share them. The [analyst's](analyst-suggestions.md#suggested-actions) **Caption** action captions with this saved setup too.

A setup saved before this change is copied over the first time each browser opens the updated app. If a second browser holds a different one, you are asked which to keep.

## Post-processing options

- **Strip refusal phrases & identity guesses** — removes the usual "I'm sorry, I can't…" boilerplate and speculative name-guessing
- **Strip thinking blocks** — removes `<think>…</think>` spans and reasoning preambles, which reasoning-capable models emit ahead of the caption proper
- **Normalise underscores in prose** — `word_word` → `word word`; applies to prose styles only, so booru tags keep their underscores
- **Strip hedging phrases** — "It appears to be a cat" → "a cat"
- **Merge redundant tags** — drops a tag that is contained in a longer one in the same caption (`tail` when `long tail` is present) and collapses exact duplicates; tag styles only → [details](tag-consolidation.md)
- **Save backup of previous caption to `.caption.bak`** — backs up the original `.txt` sidecar before overwriting
- **Rename files using subfolder name and increment** — after each caption is saved, rename the image file to `{subfolder_slug}_{NNN}.ext` (or `image_{NNN}.ext` for root images); useful for building consistently named datasets
- The backup and rename options work in single-model runs only. Add a second step and both are greyed out, because a pipeline does not support them yet
- **Target resolution preprocessing** — when a target width/height is set, each image is center-cropped to that aspect ratio and scaled to that resolution *in memory* before being sent to the model; no files are written to disk

### The AI-artifacts flag

Whenever a generated caption contains a thinking block or a hedging phrase, the image is
flagged `has_ai_artifacts` — **whether or not** the matching strip option is ticked. The
flag records that the model produced cruft, so it stays on even when the cruft was cleaned
up, letting you find and re-caption those images later. It clears if the caption is
emptied.

This is the one quality flag scoring never sets. It shows up beside the scoring flags in
the dataset flag counts, the gallery filters and the **Exclude quality flags** option below
→ [details](reading-scores.md#quality-flags)

## Delimiter mode

Controls how a new caption is merged with an existing one:

| Mode | Behaviour |
|---|---|
| **Overwrite** (default) | Replaces the existing caption entirely |
| **Append** | Adds new text after the existing caption: `existing + delimiter + new` |
| **Prepend** | Adds new text before the existing caption: `new + delimiter + existing` |

The **delimiter** is the separator string inserted between the two parts when appending or prepending (default `", "`). Merge only runs when the image already has a non-empty caption; images with no prior caption always receive just the new text regardless of mode.

Note: Overwrite mode with *Uncaptioned only* scope skips already-captioned images; Append and Prepend always process all images in scope. This holds for single-model runs and pipelines alike; in a pipeline, the first step's mode decides.

## Scope and filters

These are the **Which images** section of the Captioning page. Check mode has the same
section, with its own choices but the same filters, so a flag you skip in one mode is
skipped in the other too. The gallery's **Caption** action has none of them: it captions
exactly the selected images, captioned or not, and its delimiter mode decides whether a new
caption replaces or joins the old one.

- **Scope**: Uncaptioned only, Selected, or Re-caption all, each with how many images **Run captioning**
  would caption with it. The
  selection is not kept when you reload the page, so *Selected* with nothing selected in
  this dataset blocks **Run captioning** (and Run Detection) with a note, rather than captioning the whole
  dataset. Pick images in the gallery, then open the Captioning page from the sidebar.
- **Subfolder**: limit the run to one subfolder (shown when subfolders exist). *Selected*
  does not use it, since the selection names the images.
- **Min aesthetic score**: skip images below this score (requires aesthetic scoring to have been run first)
- **Skip images flagged as**: click a flag to skip the images that carry it: blurry, noisy,
  near-uniform, watermarked, duplicate, NSFW, AI artifacts, or rejected by a run's gate

## Caption Pipeline

Chain two or more captioning steps that run in sequence as a single job:

- Each step has its own model, style, custom prompt, and delimiter settings
- Use `{previous_caption}` in a step's custom prompt to inject the prior step's output into the next model — enables iterative refinement (e.g. WD14 tags as input to an Ollama narrative prompt). In the first step it is the caption the image already has: see [Building on the current caption](caption-models.md#building-on-the-current-caption)
- Added with **+ Add Pipeline Step** in the Captioning page's **Pipeline** section (the gallery's Caption action runs one model only)
- Uses the same scope and filters as a single-model run
- Runs as a background job with the same queue and progress display as a single-model run

## Job queuing

Multiple captioning or pipeline jobs can be submitted while one is already running; they execute serially and each can be cancelled independently. Within one job, an OpenAI-compatible provider or Ollama can be sent several images at once: see **Max concurrent requests** in [Settings](llm-providers.md#llm-providers). A queue badge on the **Live progress** panel shows how many jobs are waiting. Each job shows a descriptive auto-generated name (model and image count) in the queue; enter a custom **label** in the optional field above **Run captioning** to tell runs apart more easily.

## Prompt Preset Manager

Save and reload named combinations of model, style, and custom prompt text so you can reproduce captioning runs without re-entering settings.

Presets are saved in the app rather than your browser, so they are the same in every browser and survive clearing browser data. Presets saved before this change are copied over the first time each browser opens the updated app, and identical ones are merged.

On the Captioning page, the **Presets** row above the prompt box holds one chip per saved preset:

- Click a chip to load its style and prompt; the model stays as it is. A toast says `Loaded "name"`.
- Click **+ Save current as preset**, type a name in the **Preset name…** box and press **OK** or Enter. A toast says "Preset saved". **Cancel** or Esc backs out. In a pipeline step's card, the button is greyed out until the step has a model.
- Click the **×** on a chip to delete that preset. There is no confirmation.

The gallery's Caption dialog and the image detail page have a collapsible **Presets** box instead. It has **Save current as preset**, and a trash icon appears on each preset when you hover over it.
