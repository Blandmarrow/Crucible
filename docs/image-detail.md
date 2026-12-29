# Image Detail

Inspect and edit a single image: view metadata and scores, edit captions with built-in helpers, apply crop, upscale, LUT, or watermark tools, manage labels and provenance, and inspect AI generation metadata. Browsing and filtering the grid is covered in [Gallery](gallery.md).

Available from: clicking any thumbnail in the **Gallery**.

## Viewing and editing an image

### Navigation and selection

- **Keyboard stepping** — Press `←` and `→` to step through images *within the subfolder and filters you came from*, continuing seamlessly across page boundaries. Press `Backspace` to go back to the Gallery ([Keyboard Shortcuts](keyboard-shortcuts.md)).
- **Live job tracking** — While ComfyUI generation, folder import, rescan, frame extraction, or version restore adds images, `←` and `→` reach new images without leaving the page. The counter between the arrows adds a dimmer total (*12 / 100 · 347*) showing all matching images as the run grows (omitted when it equals the second number).
- **Selecting and deleting** — Press `Space` or click **Select** (checkbox icon in the toolbar) to toggle the image in the active selection. Press `Delete` to open the delete confirmation.
- **Label hotkeys** — When label hotkeys are enabled, pressing a label's single-character hotkey (`a`–`z` or `0`–`9`) toggles that label directly on the open image ([Labels](labels.md)).

### Caption editor and helpers

- **Live token counter** — Shows word count and GPT-2 BPE token count (Byte Pair Encoding, the subword count used by CLIP and diffusion text encoders). The counter turns amber around 90% of the dataset's caption token limit and red at the limit (77 for CLIP by default, unless the dataset sets another limit); hover over it to see the exact limit.
- **Caption check** — Whenever the image has a saved caption, **Check this caption** appears under **Save** to [check it against the image](caption-check.md) using the provider and model last selected in **Check captions** (or open **Check captions** if none is chosen). Once checked, the verdict line also appears under **Save** with the verdict, model, and time (for example, *Caption check: no (−2.31) · model · 2 days ago*) alongside **Check again**; a "no" appears in the warning color, and *stale* appears if the caption or pixels changed since. Save edits before checking.
- **Other captions** — A collapsible section below the editor showing up to 8 captioned images from the same dataset to help keep style consistent (remembers open state and mode).
  - Match by **Shared tags** (weights rare tags higher than common ones like `1girl`; prose captions match on shared words), **Objects** (same detected objects), **Looks alike** (nearest images by CLIP embedding — a visual similarity vector — once **Style embeddings · CLIP** has been run on **Score images**), or **Recent** (most recently captioned).
  - Each row offers **Copy**, **Add N tags** (hover over it to preview; unsaved until Save), and **Open** (stepping with `←` / `→` continues only if the opened image is in your gallery view).
- **Check tags on Danbooru** — Shown under **Merge redundant tags** for tag captions. Checks each tag against `danbooru.donmai.us` on click and lists issues first: **alias** (Danbooru renames it, such as `yellow hair` → `blonde hair`), **rare** (under 100 posts when a close tag has at least 100× more), and **not found** (with the closest valid tag when one exists). Click **Replace** to swap a tag while keeping spaces or underscores (unsaved until Save); valid tags collapse under a link. Reports cleanly if Danbooru is unreachable.
- **Synonym suggestions** — Off by default; enable in **Settings → UI Behavior**. Runs offline using an ~10 MB English dictionary downloaded once when enabled (offered in the card if missing).
  - Double-click a word or select up to four words in the caption to open alternatives grouped by meaning with short definitions. Base forms are resolved automatically (`geese` shows words for `goose`, noted in the header).
  - Click a word to replace your selection while preserving capitalization and (in tag captions) underscores. The card stays open to try other options, with **Put back** to restore the original word (unsaved until Save). Press `Esc`, type, or click outside the caption box to close; clicking inside leaves it open so you can double-click another word right away.

### Image tools and panels

- **Editing toolbar** — Crop, upscale, apply LUT color grades, detect/segment objects, click **Remove Watermark** ([watermark removal](editing.md#watermark-removal)), or click **Ask the analyst** (beside **`? Guide`**) to attach this image and open Analyst chat beside it ([Showing the analyst images](analyst-chat.md#showing-the-analyst-images)).
- **Quality scores & `Scores stale` chip** — Displays technical, aesthetic, watermark, NSFW, and style scores. When pixels change in place after scoring, a **`Scores stale`** chip flags outdated scores ([Stale scores](reading-scores.md#stale-scores)).
- **Labels panel** — Collapsible section to view, add, or remove dataset labels on this image ([Labels](labels.md)); stays open or collapsed as you step between images.
- **Attributes panel** — Collapsible section below **Labels** whenever the dataset defines at least one [attribute axis](attributes.md) (hidden on 0-axis datasets). The header shows axis coverage (`X / Y tagged`) plus a `Stale` badge when collapsed with stale tags; expanding it shows provenance counts (`N AI · M Manual`). When any attribute is stale, an inline amber callout explains whether the image's pixels, an axis rubric, or both changed and offers **Mark verified** to confirm all axes at once. Each axis row shows an `AI` badge (with model and confidence) or `Manual` badge, a per-axis **Verify** button when stale, **×** to clear, and value buttons: on a **single-choice** axis, clicking a value sets it to `Manual` and clears stale (clicking the already-active value clears it); on a **multi-choice** axis, clicking a value only adds or removes that one value as `Manual`, while other values keep their `AI` provenance and stale state until you click per-axis **Verify** or bulk **Mark verified**.
- **Source & License panel** — Shows the image's effective source, URL, license badge, and attribution, marking fields inherited from the dataset vs. set on the image, with an edit button to override any field ([details](provenance.md)).

## Generation metadata

PNG metadata from AUTOMATIC1111 and ComfyUI workflows is extracted on import and displayed per image: prompt, negative prompt, model, sampler, scheduler, steps, CFG scale, seed, VAE, LoRAs, and size.

- **ComfyUI prompt tracing** — Positive and negative prompts reflect the text reaching the sampler's positive and negative inputs. When part of a prompt is generated at runtime (for example, by an LLM node), that output is not stored in the PNG, so the panel names the node and shows the instruction it received.
- **View workflow** — Opens the ComfyUI workflow in a full viewer:
  - **Graph tab** — Draws nodes at their canvas positions. Drag to pan, scroll to zoom, and press **Fit** to frame the graph. Positive and negative prompt paths are outlined in green and red; click a node to inspect its settings. Muted and bypassed nodes appear faded.
  - **JSON tab** — Shows the raw workflow JSON with a search box, **Copy**, and **Download .json** to load it back into ComfyUI.
