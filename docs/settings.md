# Settings

Route: `/settings` (supports `?tab=<id>` deep links such as `/settings?tab=analyst`) — accessible from the sidebar. Settings are grouped into ten tabs. Click **`? Guide`** in the top right for a quick summary, and hover or click inline **?** help tips next to individual settings for details.

The Labels tab is covered in [Labels](labels.md), and the LLM Providers and Analyst tabs are covered in [LLM Providers & Analyst](llm-providers.md).

The line under the page title shows your Crucible version (for example, `Crucible 1.5.0`) with a **Release notes** link to that release on GitHub. The same version appears at the top of the sidebar on every page; include it when reporting bugs.

## Gallery

Browser-local preferences that take effect immediately:

- **Images per page** (`25` / `50` / `100` / `200`) — controls gallery pagination and detail-view prefetch. Lower values use less memory with large, high-resolution datasets.
- **Selection checkbox size** (`14–32 px`, default `18`) — adjusts the checkbox size on gallery thumbnails with a live preview; open galleries update as you drag.
- **Subfolder rename on move** (*Rename to subfolder name* by default, or *Keep original filenames*) — when disabled, moving images to a subfolder updates metadata only without renaming files.
- **License badge on cards** (off by default) — shows each image's effective license on its thumbnail, including a muted **No license** badge when none is set. Updates all open galleries immediately and is unaffected by **Reset sort and filters** → [details](provenance.md).
- **Style match meter on cards** (on by default) — shows a thin percentile bar under each thumbnail comparing its style-similarity score against the rest of the dataset → [details](style-similarity.md#reading-the-score). Images without a style score show no bar, and turning this off stops the gallery from fetching the distribution. Updates open galleries immediately and is unaffected by **Reset sort and filters**.
- **Attribute summary on cards** (on by default) — shows a compact 1-line attribute summary above the caption on gallery cards when a dataset defines structured attribute axes. Updates open galleries immediately and has no effect on datasets with zero axes.
- **Gallery defaults** — default sort order, caption filter (*All* / *Captioned only* / *Uncaptioned only*), and quality flag filter. Applied on your first visit to a dataset; after that, your last-used filters are remembered per dataset across browser restarts until you click **Reset sort and filters** in the gallery's **Filters** panel.

## Captioning

Browser-local preferences that take effect immediately (applied when the Captioning page loads model data):

- **Default model** — if the saved model is temporarily unavailable (for example, Ollama is stopped or a provider is loading), the field shows blank while keeping your choice until the service returns.
- **Default caption style**
- **Default scope** (*Uncaptioned only* / *All images*)
- **Default delimiter mode** (*Overwrite* / *Append* / *Prepend*)
- **Strip refusals** (default on)
- **Rename on caption** (default off)
- **Save backup** (default off)
- **Reset remembered Captioning configuration** — clears the remembered Captioning page setup so the defaults above apply on the next visit. This resets the shared global setup for all browsers and clears this browser's remembered filters across **every** dataset (other browsers keep their own dataset filters).

## UI Behavior

Preferences that take effect immediately (browser-local unless noted):

- **Appearance** — *Dark* (default), *Light* (low-glare gray with dark chips on image overlays and the viewer), or *Match system* (tracks your OS theme automatically). Saved per browser.
- **Delete confirmation default button** — *Cancel (safe default)* or *Confirm delete*.
- **Show Booru Browser in sidebar** (on by default) — controls whether **Booru** appears in the sidebar's bottom Utility Dock (4 slots) or collapses it to 3 slots (**Files**, **Logs**, **Settings**). Updates immediately.
- **Auto-rescan dataset on open** (off by default; **server-side**, shared across browsers) — scans a dataset's folder on disk for new images and `.txt` captions added outside Crucible whenever you open its gallery.
- **Synonym suggestions** (off by default) — selecting a word in the **Image Detail** page caption editor shows related words grouped by meaning. Turning it on downloads an English dictionary once (Open English WordNet 2025, ~10 MB download stored as a 24 MB file in `data/dictionary/`), then works offline. The toggle is browser-local while the dictionary is shared across the install; click **Remove** to delete it. Dictionary license and credits are in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md).

## Quality Thresholds

Click **Save** after editing thresholds; changes apply to the next scoring or detection run, and **Health** also offers **Re-flag from stored scores…** to update blur, noise, uniformity, watermark, and NSFW flags without re-running models. Click the inline **?** tips in this tab for metric notes.

| Setting | Controls |
|---|---|
| **Blur threshold** | Flags images below this sharpness value as blurry (Laplacian variance; default `100`, higher = stricter) |
| **Noise threshold** | Flags images above this grain level as noisy (smooth-region standard deviation; default `15`, lower = stricter) |
| **Uniformity threshold** | Flags flat or near-blank images below this contrast value as near-uniform (grayscale standard deviation; default `12`, higher = stricter) |
| **Duplicate threshold** | Groups images within this visual distance as duplicates (perceptual hash / pHash Hamming distance; default `8`, lower = stricter) |
| **Watermark threshold** | Flags images at or above this confidence (`0–1`) as watermarked (CLIP zero-shot score; default `0.6`, lower = stricter) |
| **NSFW threshold** | Flags images at or above this confidence (`0–1`) as NSFW (Marqo NSFW classifier; default `0.5`, lower = stricter) |
| **DINO box confidence** | Minimum confidence (`0–1`) for a Grounding DINO box sent to SAM 2 (default `0.35`, higher = stricter) |
| **SAM 3 confidence** | Minimum confidence (`0–1`) to keep a SAM 3 segmentation mask (default `0.5`, higher = stricter) |

Saved by the same **Save** button:

- **Unload scoring models when a run finishes** (default on) — frees VRAM held by the aesthetic, DINOv2, and NSFW models as soon as a scoring run finishes, cancels, or fails (only models loaded by that run are unloaded). Turn this off to re-score repeatedly without reloading models; the **Score images** page then shows an **Unload models · N GB** button to free VRAM manually. See [Quality Scoring](scoring.md#vram-after-a-run).

## Versioning

Configure version control settings (see [Dataset Versioning](versioning.md)):

- **Version control mode** (*Off* / *Manual* / *Auto*; requires **Save**) — controls whether snapshots are disabled, copied eagerly, or backed up copy-on-write.
- **Branch snapshot behavior** (*Ask before branching (Recommended)* or *Auto-create snapshots*; browser-local, saves immediately) — controls whether Crucible prompts before checkout and branch creation or creates safety snapshots automatically.

## LLM Providers

Add, edit, and delete OpenAI-compatible providers used for captioning, the Analyst, and ComfyUI prompt writing → [details](llm-providers.md#llm-providers).

## Analyst

Configure token budgets, what each provider may receive, CPU CLIP text queries, and tool support for Analyst chat → [details](llm-providers.md#analyst).

## ComfyUI

Server-side settings shared across all datasets (see [ComfyUI Generation](comfyui.md)). Both fields require **Save**:

- **Server URL** — base URL of your ComfyUI server (default port `8188`). Use **Test connection** to verify reachability from the machine running Crucible before saving.
- **Workflow folder** — default folder scanned by **Scan folder…** on the ComfyUI page (with a **Browse…** picker for paths on the Crucible host).
- **Local LLM GPU handoff** — links straight to **Settings → LLM Providers → Local GPU Handoff**, which coordinates VRAM across local LLM servers, ComfyUI, and local ML models → [details](llm-providers.md#local-gpu-handoff).

## API Keys

Manage three credentials from the UI instead of manually editing `.env` and restarting:

| Key | What it unlocks |
|---|---|
| **HuggingFace token** | Downloading gated models such as PaliGemma-2. Create a token at [huggingface.co/settings/tokens](https://huggingface.co/settings/tokens) and accept the model's license first |
| **Gelbooru API key** | Higher rate limits for Gelbooru tag lookups in **Booru Browser** (page heading **Booru tags**; see [Booru tag lookup](workspace.md#booru-tag-lookup)). Safebooru needs no key |
| **Gelbooru user ID** | Numeric ID paired with the Gelbooru API key — both are required, or lookups remain anonymous |

Each row shows its active source (**Saved here**, **Inherited from `.env`**, or **Not set**) and displays only the last four characters of the current key.

- **Saved keys override `.env`** — if both are configured, the value saved on this page wins, and the status line shows which is active.
- **Clear reverts to `.env`** — clicking **Clear** removes the Settings override; if `.env` still defines a value, the row switches back to *Inherited*. Leaving a field blank leaves its current value unchanged.
- **Immediate effect** — no restart required. A new HuggingFace token applies to the next model download (in-progress downloads keep the token they started with).
- **Storage note** — keys are stored unencrypted in the local SQLite database, the same as LLM provider keys. Crucible has no login and its File Browser can read `.env`, so secure the host machine itself.

Setting keys in `.env` continues to work without changes (see the API keys section of the [README](../README.md)).
