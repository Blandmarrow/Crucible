# AI Captioning

Batch-caption any selection of images from the **Captioning** page. For details on each model and how to choose one, see [Caption models](caption-models.md).

You can also **import** captions instead of generating them: from `.txt` sidecars during folder import, via the per-dataset **Import captions** dialog, or by dragging a `.txt` file onto an image. See [Getting images in](datasets.md#getting-images-in).

## The Captioning page

The page has two modes, chosen with the switch at the top right (next to the **`? Guide`** button for a quick page overview):

- **Write captions** runs a caption job over many images.
- **Check captions** asks a vision model whether each caption matches its image. See [Checking captions against images](caption-check.md).

The page reopens in the mode you used last.

Settings are grouped into collapsible sections on the left. Click any section title to collapse or expand it. A collapsed section displays a one-line summary of its current setting and stays collapsed the next time you visit. **Write captions** has six sections:

- **Model and prompt**: Choose the model, caption style, and custom prompt. **Ollama** and **OpenAI-compatible** models offer `detailed`, `short`, `tags`, and `booru` styles (switching models automatically adjusts incompatible styles). The custom prompt box is shown for **JoyCaption**, **Ollama**, and **OpenAI-compatible** models (hidden for Florence-2, PaliGemma-2, and WD14, which do not take free-form prompts). Your saved prompt presets—alongside built-in presets such as **Verify & Prune**—appear as chips right above the prompt box; click one to load it. For **OpenAI-compatible** models, optional **Temperature** (`0`–`2`, blank uses the server default) and **Disable thinking** (sends thinking-off parameters, retrying without them if the server rejects them) controls appear in this section and in each OpenAI-compatible pipeline step. OpenAI-compatible providers (local or remote) require **Allow sending images to this provider** enabled in Settings → [LLM Providers](llm-providers.md#llm-providers); providers with **Send images** off are blocked with a prompt to enable it there. On billed providers, captioning and pipeline jobs count toward the daily billed token budget in Settings → [Analyst](llm-providers.md#analyst) and stop cleanly before the next image if the daily cap is reached.
- **Which images**: See [Scope and filters](#scope-and-filters).
- **Existing captions**: See [Delimiter mode](#delimiter-mode).
- **Post-processing**: See [Post-processing options](#post-processing-options).
- **More**: Set target resolution (hidden for WD14, which ignores it; shows an amber warning when the chosen size exceeds the OpenAI-compatible provider's or Ollama's **Max image size** cap), the WD14 tag threshold, or Florence-2 object detection (**Run Detection**). The last two are grayed out unless the selected model supports them.
- **Pipeline**: Chain additional captioning steps after the first. See [Caption Pipeline](#caption-pipeline).

The right-hand column shows how many images **Run captioning** will process, updating live as you adjust scope, filters, or **Existing captions**. Below the count are the optional job label, **Run captioning** (or **Run Pipeline (N steps)** when pipeline steps are added), live job progress, and a summary of the last caption run on this dataset. This column stays visible as you scroll, or moves above the settings in narrow windows.

## Your setup is remembered

Crucible saves your model, prompts, options, and pipeline steps in the app as you edit them, so your setup stays consistent across browsers and survives clearing browser data. Click **Reset to defaults** to clear them. Subfolder and quality filters are remembered per dataset in each browser and shared between **Write captions** and **Check captions**. The [analyst's](analyst-actions.md#available-actions) **Caption** action uses this saved setup as well.

## Post-processing options

- **Strip refusal phrases & identity guesses** — removes boilerplate refusals ("I'm sorry, I can't…") and speculative name-guessing.
- **Strip thinking blocks** — removes `<think>…</think>` spans (including unclosed `<think>`), reasoning preambles, and channel markers (`to=user<|message|>`, Harmony `<|channel|>final<|message|>`) that reasoning-capable models output before the caption.
- **Normalize underscores in prose** — turns `word_word` into `word word` for prose styles only, leaving booru/tag styles untouched.
- **Strip hedging phrases** — simplifies hedged wording such as "It appears to be a cat" to "a cat".
- **Merge redundant tags** — removes tags contained inside a longer tag in the same caption (such as `tail` when `long tail` is present) and collapses exact duplicates; applies to tag styles only → [details](tag-consolidation.md).
- **Save backup of previous caption to `.txt.bak`** — saves a backup copy of the existing `.txt` sidecar to `.txt.bak` before overwriting.
- **Rename files using subfolder name and increment** — renames each image after saving its caption to `{subfolder_slug}_{NNN}.ext` (or `image_{NNN}.ext` in the dataset root) for consistent dataset filenames.
- The backup and rename options apply to single-model runs only; adding a pipeline step grays them out.
- **Image Detail & gallery toolbar controls** — the gallery selection bar's **Caption** dialog and **Image Detail**'s AI Generate / Fix panel both include a collapsible **Post-processing** section (seeding cleanup flags from your saved Captioning defaults, while keeping **Save `.txt.bak` backup** off by default so you opt in per run) plus OpenAI-compatible **Temperature** and **Disable thinking** controls.
- **Target resolution preprocessing** — when you set a target width and height under **More** (not shown for WD14), each image is center-cropped to that aspect ratio and scaled in memory before being sent to the model. No files on disk are modified. If the target exceeds the provider's or Ollama's **Max image size**, an inline warning shows the actual downscaled long edge that will be sent.

### The AI artifacts flag

Whenever a generated caption contains a thinking block, hedging phrase, or was truncated at the model's token limit (OpenAI-compatible `finish_reason="length"` or a local ML captioner hitting `max_new_tokens` without EOS), Crucible flags the image with `has_ai_artifacts` — **whether or not** the matching strip option is checked. Keeping the flag even after cleanup lets you locate and re-caption those images later. Clearing the caption clears the flag.

Unlike other quality flags, scoring never sets **AI artifacts**. It appears alongside scoring flags in dataset flag counts, gallery filters, and **Skip images flagged as** → [details](reading-scores.md#quality-flags).

### The Negative phrasing flag

When a prose caption contains negative visual-absence wording (such as `"no visible architecture"`, `"no background"`, `"there are no people"`, `"does not contain any text"`, or `"without any distractions"`), Crucible flags the image with **Negative phrasing** (`has_negations`). Tag-style captions are skipped automatically so Danbooru and WD14 tag lists like `no humans` or `no_shoes` stay clean.

The flag updates automatically on every caption write, manual or bulk edit, import, snapshot restore, and snapshot duplicate, and backfills existing captions and snapshots once on upgrade. It surfaces as a **Captions with negative phrasing** warning on [Health](analyst.md#what-it-checks) and appears on Image Detail, dataset flag counts, gallery filters, and **Skip images flagged as** → [details](reading-scores.md#quality-flags).

## Delimiter mode

Controls how a new caption combines with an existing caption:

| Mode | Behavior |
|---|---|
| **Overwrite** (default) | Replaces the existing caption completely |
| **Append** | Adds new text after the existing caption (`existing + delimiter + new`) |
| **Prepend** | Adds new text before the existing caption (`new + delimiter + existing`) |

The **delimiter** is the separator inserted between the two parts when appending or prepending (default `", "`). Merging only runs when an image already has a non-empty caption; uncaptioned images always receive only the new text.

With **Overwrite** and *Uncaptioned only* scope, already-captioned images are skipped. **Append** and **Prepend** always process every image in scope. In a pipeline, the first step's mode determines this behavior.

## Scope and filters

These controls live in the **Which images** section. **Check captions** uses the same section with its own scope choices and shared filters, so any flag skipped in one mode is skipped in the other. The gallery's **Caption** action ignores these filters — it always captions the exact images you selected, using its delimiter mode to replace or join existing captions.

- **Scope**: Choose *Uncaptioned only*, *Answered "no"* (re-captions images whose current [caption check](caption-check.md) answered `"no"`, while keeping your subfolder, minimum aesthetic score, and skip-flag filters active), *Selected*, or *Re-caption all*. Each choice shows how many images will be processed. Because gallery selections clear on page reload, choosing *Selected* with nothing selected blocks **Run captioning** (and **Run Detection**) with a note instead of running on the whole dataset. A custom prompt containing `{previous_caption}` also blocks **Run captioning** under *Uncaptioned only* with **Overwrite**, because those images have no caption yet. Florence-2 **Run Detection** uses *Selected* or runs on the whole dataset/subfolder (ignoring *Uncaptioned only* and min aesthetic score), and is disabled under *Answered "no"*. Select images in the gallery first, then open **Captioning** from the sidebar.
- **Subfolder**: Limit the run to one subfolder (shown when subfolders exist). Ignored when **Scope** is *Selected*.
- **Min aesthetic score**: Skip images below this score (requires aesthetic scoring first).
- **Skip images flagged as**: Click any quality flag to exclude matching images — blurry, noisy, near-uniform, watermarked, duplicate, NSFW, AI artifacts, Negative phrasing, or Gate-rejected.

## Caption Pipeline

Chain two or more captioning steps that run in sequence as a single background job:

- Each step has its own model, style, custom prompt, and delimiter settings.
- Use `{previous_caption}` in a step's custom prompt to pass the prior step's output into the next model (for example, feeding WD14 tags into an Ollama prose prompt). In the first step, `{previous_caption}` inserts the image's current caption — see [Building on the current caption](caption-models.md#building-on-the-current-caption).
- Click **+ Add Pipeline Step** in the **Pipeline** section to add steps (the gallery's **Caption** action runs a single model only).
- Pipelines share the same scope, filters, job queue, and live progress display as single-model runs.

## Job queuing

You can queue multiple captioning or pipeline jobs while one is already running. Jobs run one after another, and you can cancel each job independently. Within a single job, OpenAI-compatible providers and Ollama can process several images in parallel — see **Max concurrent requests** in [Settings](llm-providers.md#llm-providers).

A queue badge on the **Live progress** panel shows how many jobs are waiting. Each job gets an automatic name (model and image count), or you can enter a custom **label** above **Run captioning** to tell runs apart.

## Prompt Preset Manager

Save and reuse named combinations of style and custom prompt text without retyping settings. Presets are saved in the app rather than the browser, so they stay available across browsers and survive clearing browser data.

On the **Captioning** page, the **Presets** row above the prompt box displays built-in presets alongside one chip per saved preset:

- **Verify & Prune** *(built-in `audit` chip)*: loads an audit prompt using `{previous_caption}` to remove unsupported details and negative phrasing and fix unambiguous visible errors without inventing new details. Because the prompt already places `{previous_caption}`, it leaves **Include current/previous caption** unchecked (so it never leaks into other presets). For OpenAI-compatible models, leaving **Temperature** blank with **Disable thinking** checked sends temperature `0` at run time (without saving `0` into your defaults) and reverts to the model default whenever thinking is on or you switch presets. Built-in chips are read-only and cannot be deleted.
- Click any saved chip to load its style and prompt while keeping your selected model. A toast confirms `Loaded "name"`.
- Click **+ Save current as preset**, type a name in **Preset name…**, and click **OK** or press Enter. Click **Cancel** or press Esc to close without saving. Inside a pipeline step, this button stays grayed out until you pick a model for that step.
- Click the **×** on a saved chip to delete the preset immediately (no confirmation prompt).

The gallery's **Caption** dialog and the **Image Detail** page use a collapsible **Presets** panel instead, with **Save current as preset** and a trash icon on hover to delete presets.
