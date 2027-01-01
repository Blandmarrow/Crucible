# Caption models

This guide covers choosing a captioning model, JoyCaption styles, building on an existing caption, troubleshooting uncaptioned images, and unloading models to free VRAM. For the **Captioning** page layout, scope and filters, delimiter modes, pipelines, and presets, see [AI Captioning](captioning.md).

You can batch-caption any selection of images using one of these backends:

| Model | VRAM | Notes |
|---|---|---|
| **Ollama** | varies | Connects to a local Ollama server on `localhost:11434` |
| **Florence-2** | ~5.5 GB | `microsoft/Florence-2-large`; styles: short, detailed, tags |
| **Florence-2 PromptGen v2** | ~5.5 GB | `MiaoshouAI/Florence-2-large-PromptGen-v2.0`, fine-tuned for Stable Diffusion prompts; styles: short, detailed, promptgen |
| **PaliGemma-2 3B** | ~6 GB | `google/paligemma2-3b-pt-448` — **the only gated model**: requires a HuggingFace token and accepting the license on the model page. Styles: short, detailed, tags, booru |
| **JoyCaption Alpha Two** | ~17 GB | `fancyfeast/llama-joycaption-alpha-two-hf-llava` — Llama 3.1 8B + SigLIP; 12 styles (see below); supports custom prompts |
| **JoyCaption Beta One** | ~17 GB | `fancyfeast/llama-joycaption-beta-one-hf-llava` — Llama 3.1 8B + SigLIP2; 12 styles (see below); supports custom prompts |
| **WD14 Tagger** | CPU only | Booru-style tag output (Eva02 Large, ViT Large, or SwinV2); downloads from SmilingWolf on HuggingFace; adjustable confidence threshold |
| **OpenAI-compatible** | — | Any provider with a `/v1/chat/completions` vision endpoint (Gemini, Groq, OpenAI, LM Studio, llama.cpp, etc.); configured in **Settings → LLM Providers** |

Each entry in the model picker shows a one-line summary of its publisher, base model, and style behavior. Only PaliGemma-2 notes a token requirement, because it is the only gated model.

The picker lists **captioning models only** — scoring, detection, and embedding models (see [Quality Scoring](scoring.md) and [Detection](detection.md)) never appear here. The same list feeds the **Captioning** page, the gallery's **Caption** action, the **Image Detail** sidebar, and **Settings → Captioning → Default model**.

If a saved configuration references a model Crucible cannot caption with (such as a detector left in a pipeline step), **Run captioning** is disabled and that step explains why, preventing the job from failing partway through. A model that is simply unavailable right now (for example, when Ollama is stopped) shows a note instead of blocking the button.

### JoyCaption styles

| Style | Output |
|---|---|
| `descriptive` | Detailed prose description |
| `casual` | Casual-tone description |
| `straightforward` | Factual, no-speculation caption |
| `sd_prompt` | Stable Diffusion prompt |
| `midjourney` | MidJourney prompt |
| `danbooru` | Danbooru-style tag list (comma-separated) |
| `e621` | e621-style tag list (comma-separated) |
| `rule34` | Rule34-style tag list (comma-separated) |
| `booru_like` | Generic booru tag list (comma-separated) |
| `art_critic` | Art-critic analysis (composition, style, symbolism) |
| `product` | Product listing caption |
| `social_media` | Social media post caption |

Tag styles (`danbooru`, `e621`, `rule34`, `booru_like`) output comma-separated tags directly into the caption text, just like WD14. A custom prompt overrides the chosen style prompt completely.

## Building on the current caption

Prompt-capable models — Ollama, OpenAI-compatible providers, and JoyCaption — can read an image's existing caption and improve it instead of starting from scratch. Florence-2, PaliGemma-2, and WD14 ignore prompts, so these options do not appear for them.

- **In any custom prompt**, `{previous_caption}` inserts the image's current caption (or an empty string if it has none).
- **On the Captioning page**, checking **Include current caption** on the first step passes the existing caption to the model; if the prompt box is empty, it asks the model to improve the caption. This option is grayed out when **Scope** is *Uncaptioned only* with **Overwrite**, because those images have no caption yet. Later pipeline steps offer **Include previous caption** to pass the prior step's output instead.
- **Built-in Verify & Prune preset**: click the **Verify & Prune** chip in the **Presets** row (on Step 1 or any pipeline step) to load an audit prompt using `{previous_caption}` that removes unsupported details and negative phrasing and fixes unambiguous visible errors. It leaves **Include current/previous caption** untouched, and for OpenAI-compatible models supplies temperature `0` at send time when **Disable thinking** is checked and **Temperature** is left blank (see [Prompt Preset Manager](captioning.md#prompt-preset-manager)).
- A job reads each caption at the moment it **starts**, so a queued job automatically builds on the results of an earlier job that updated the same images.
- **On the Image Detail page**, open **Generate with AI** and choose **Fix current**. Pick a model, describe what needs fixing (for example, `"the broken glass is their reflection in a cracked mirror"`), and click **Fix Caption**. Any unsaved edits in the caption box are saved first. When the rewrite returns, the new caption is saved automatically; click **Undo fix** (then **Save**) to revert to the previous text. If the model fails or returns nothing, Crucible notifies you and leaves your caption unchanged.

## When images come back uncaptioned

Some images can finish a run without a caption. Every uncaptioned image is **counted and named**: the **Captioning** page displays an amber `"N images failed"` badge explaining why, and the same summary appears on the job's row on the **Logs** page. Existing captions on failed images are never cleared.

Four common causes and how to fix them:

- **`"returned no caption text."`** — The provider replied, but with empty text. This usually happens when a reasoning model spends its entire token budget thinking: raise **Max tokens** in **Settings → LLM Providers** (the terminal log shows the model and `finish_reason`). For WD14, the message instead reports *no tags above the confidence threshold* — lower **Tag threshold**.
- **`"had their entire caption removed by post-processing."`** — The model returned only a thinking block or refusal, and **Strip thinking blocks** or **Strip refusal phrases** removed all of it. Disable the matching strip option to inspect the raw reply, or adjust your prompt.
- **`"timed out: provider '...' did not respond within ..."`** — The provider (OpenAI-compatible or Ollama) did not finish within its configured timeout. Raise **Timeout** in **Settings → LLM Providers**. If **Max concurrent requests** is above 1 on a local server (including Ollama) that queues requests, lower it instead.
- **`"were refused by provider '...' for too many requests (HTTP 429)."`** — A hosted provider rate-limited your requests. Lower **Max concurrent requests** in **Settings → LLM Providers**, or try again later.

Because these failures are usually per-image and intermittent, the fastest way to retry uncaptioned images is to run again with **Scope** set to *Uncaptioned only* and **Existing captions** set to *Overwrite* (see [Scope and filters](captioning.md#scope-and-filters) and [Delimiter mode](captioning.md#delimiter-mode)). Both settings are required — switching **Existing captions** to *Append* or *Prepend* processes the entire dataset instead.

If an image already had a caption that was left intact after a failure (such as a stripped reply or refusal), *Uncaptioned only* skips it by design. Select those images in the gallery and retry with **Scope** set to *Selected*.

## Model management

When a local model is loaded in VRAM, an **Unload model** button appears beside the model picker. Click it (it shows `"Unloading…"` while working) to free VRAM immediately without restarting Crucible. The button is disabled while a captioning job is running; if triggered from another tab, Crucible reports that the model is in use and lets the active run continue uninterrupted.
