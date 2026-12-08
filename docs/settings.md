# Settings

Route: `/settings` — accessible from the sidebar. Settings are grouped into ten tabs. The Labels tab is covered in [labels.md](labels.md).

The line under the page title shows which version of Crucible you are running, such as
"Crucible 1.5.0", with a **Release notes** link to that version's page on GitHub. The same
version shows on every page, under the Crucible name at the top of the sidebar; click it for
the same release notes. Quote the version when you report a bug.

## Gallery

Browser-local preferences, each taking effect immediately:

- Images per page: 25 / 50 / 100 / 200 — controls gallery pagination and detail-view prefetch; lower values reduce memory usage with large high-resolution datasets
- Selection checkbox size: 14–32 px (default 18) — the size of the selection checkbox on gallery thumbnails. A live preview sits next to the slider, and open galleries update as you drag
- Subfolder rename on move: *Rename to subfolder name* (default) or *Keep original filenames* — when disabled, moving images to a subfolder updates their subfolder metadata only, without renaming the files
- License badge on cards (off by default) — shows each image's effective license on its gallery card, including a muted **No license** badge for images with none at either the image or dataset level. Applies immediately to every open gallery, and is not affected by the gallery toolbar's reset button (which is why it sits outside **Gallery defaults**). Off by default because most datasets are single-source, where a badge on every card is noise → [details](provenance.md)
- Style match meter on cards (**on** by default) — a thin bar under each thumbnail showing where that image's style-similarity score falls within the dataset's own scores. A percentile rather than the raw number, because the raw score is a cosine whose scale depends on which embedding model produced it → [details](style-similarity.md#reading-the-score). Images with no style score show nothing, and switching this off stops the gallery asking the server for the distribution at all. Like the license badge, it applies immediately to every open gallery and is outside **Gallery defaults**
- **Gallery defaults** — applied on first visit to a dataset, after which the filters you last used there take precedence (they are remembered per dataset and survive a browser restart; the gallery toolbar's **Reset filters** button clears them): default sort order, default caption filter (All / Captioned only / Uncaptioned only), default quality flag filter

## Captioning

Browser-local preferences, each taking effect immediately (applied once when the Captioning page loads model data):

- Default model
- Default caption style
- Default scope (Uncaptioned only / All images)
- Default delimiter mode (Overwrite / Append / Prepend)
- Strip refusals (default on)
- Rename on caption (default off)
- Save backup (default off)

If the default model is not among the ones currently on offer — Ollama not running, an LLM
provider still loading — the field shows blank, but your saved choice is kept and reappears
as soon as that service is back.
- **Reset remembered Captioning configuration** — forgets the Captioning page's remembered setup so the defaults above apply again on the next visit. It clears the global setup, which is saved in the app and so is cleared for every browser, *and* this browser's remembered filters for **every** dataset, not just the one you last used. Other browsers keep their own filters

## UI Behavior

Preferences that take effect immediately (browser-local unless noted):

- **Appearance**: *Dark* (the default), *Light*, or *Match system*. Light is a low-glare grey, chosen so the page does not compete with your images; the thumbnail overlays and the image viewer keep their dark chips, since those sit on the pictures. *Match system* follows your computer's light or dark setting and switches when it does. The choice belongs to this browser, so another browser or computer keeps its own
- Default-focused button in destructive confirmation dialogs: *Cancel* (safe default) or *Confirm* (faster workflows)
- Branch snapshot behavior: *Ask* (shows a prompt before checkout or branch creation, letting you choose whether to create a snapshot) or *Auto* (always creates snapshots without prompting)
- **Auto-rescan dataset on open** (off by default) — when enabled, opening a dataset gallery scans its folder on disk for new images and `.txt` captions added outside the app. Unlike the settings above, this is a **server-side** preference (persisted per-install, shared across browsers)
- **Synonym suggestions** (off by default) — selecting a word in the image detail view's caption editor shows other words for it, grouped by meaning. Turning it on downloads an English dictionary once (Open English WordNet 2025, about 10 MB, converted to a 24 MB file in the app's `data/dictionary/` folder); a progress line shows under the toggle, and after that it works offline. The toggle belongs to this browser, but the dictionary is installed once for the whole app. **Remove** deletes the dictionary; turning the toggle on again downloads it again. The dictionary's licence and credits are in [THIRD_PARTY_NOTICES.md](../THIRD_PARTY_NOTICES.md)

## Quality Thresholds

Configurable number inputs (require Save; changes apply to the next scoring or detection run only):

| Setting | Controls |
|---|---|
| Blur threshold | Laplacian variance cutoff for `is_blurry` (default 100) |
| Noise threshold | Smooth-region std dev cutoff for `is_noisy` (default 15) |
| Uniformity threshold | Grayscale std dev cutoff for `is_uniform` (default 12) |
| Watermark threshold | CLIP zero-shot score cutoff for `has_watermark` (default 0.6) |
| Duplicate threshold | pHash Hamming distance cutoff for `is_duplicate` (default 8) |
| NSFW threshold | Marqo classifier score cutoff for `is_nsfw` (default 0.5) |
| DINO box confidence | Grounding DINO minimum confidence before passing a box to SAM2 (default 0.35) |
| SAM 3 confidence | SAM 3 minimum instance confidence for a segmentation mask to be kept (default 0.5) |

One checkbox below them, saved by the same **Save** button as the thresholds above it:

- **Unload scoring models when a run finishes** (default on) — free the VRAM held by the aesthetic, DINOv2 and NSFW models as soon as a scoring run ends, cancels or fails. Only the models that run loaded are freed. Turn it off to re-score repeatedly without paying the reload; the Score images page then offers an *Unload models* button instead. See [Quality Scoring](scoring.md#vram-after-a-run).

## Versioning

Version control mode (Off / Manual / Auto; see [Dataset Versioning](versioning.md)) plus branch snapshot behavior. Requires Save for the version control mode.

## LLM Providers

Add, edit, and delete OpenAI-compatible API provider configurations for use as captioning backends:

- Name and Base URL are required; API key is optional (leave blank for local servers)
- Default model — selected from a hardcoded preset list for well-known cloud APIs (Gemini, Groq, OpenAI, Together.ai), or fetched live from local servers (LM Studio, llama.cpp) via a refresh button, or typed freely
- Max image resolution — the long edge images are JPEG-encoded to before being sent (minimum 128 px, no upper limit, default 1024). Encoding only ever shrinks, so a value above an image's own long edge sends it untouched
- Max tokens — the response budget for one caption (minimum 1, no upper limit). Reasoning models spend most of it thinking before they write anything, so raise it freely for those
- Context size — how many tokens the model can read at once, for the analyst chat's [context bar](analyst-chat.md#how-full-the-context-is). Leave it at 0 and Crucible asks the server: llama.cpp, Strata and LM Studio (with the model loaded) report it, and the server's figure shows under the box. Most remote APIs and Ollama report nothing, so type the model's size here, at least 512. Changing the provider's address sets it back to 0
- Timeout — seconds to wait for one response before giving up (10–3600, default 300). A slow local reasoning model on a large image can need more than the default. It is one attempt, not a retried one, so it is also how long **Stop** can take: pressing Stop sends no new request, but waits out the requests already in flight and saves their captions. When the timeout is exceeded the images are recorded as failed, the Captioning page's amber badge names the provider and its timeout, and the job's row on the Logs page carries the same sentence as an amber line — which survives a page reload, so you can find out afterwards why a run came back short. The same value bounds the ComfyUI page's prompt generation, its blueprint drafts and its prompt rewrites.
- Max concurrent requests — how many images a captioning run sends this provider at once (1–16, default 1). A hosted API answers several requests together, and so does a local server with parallel slots: LM Studio's parallel requests, llama.cpp's `--parallel`, or vLLM. Set it no higher than the server's slots. A request the server queues behind the others waits inside its own Timeout, so a too-high number turns into timeouts. A free-tier hosted API may refuse a burst with "too many requests" (HTTP 429); the Captioning page's amber badge says so, and the fix is a lower number. Captions are saved in the same order whatever the setting
- Billed — tick it for a provider that charges per call. An automated run caps LLM calls only on billed providers. Until you tick or untick it, it follows the URL: any address that is not this machine (`localhost`, `127.0.0.1` or `::1`) counts as billed. That guess is wrong for a LAN server such as LM Studio on another machine, so untick it there. Once saved, the setting cannot be reset to "follow the URL"; it stays on whatever you chose
- Send images — lets the [caption check](analyst.md#checking-captions-against-images) send this provider your images. Until you tick or untick it, it follows the URL: on for this machine, off for anywhere else. Changing the provider's address resets it to follow the new URL, so moving a provider off this machine turns it off. Captioning is not covered by it: a caption run sends images to whichever provider you pick on the Captioning page, as before. A provider with it on shows a **Sends images** badge and, for its default model, **Check logprobs**, which tests whether the model returns the token probabilities the caption check reads. Another model is checked from the Captioning page. On a billed provider the check counts toward the analyst's daily budget. A new address or a change to Billed clears the results

Below the providers, the **Ollama** panel has one setting with its own Save button: Max concurrent requests (1–16, default 1), the same setting for Ollama, which has no provider entry. Raise it only if Ollama runs with `OLLAMA_NUM_PARALLEL` above 1.

## Analyst

Settings for the analyst chat on each dataset's Analyst page ([details](analyst-chat.md)):

- Token budgets — per chat (default 200,000) and per day (default 1,000,000), at least 1,000 each, saved with **Save budgets**. Only a billed provider meets them. Before each message Crucible adds the context to a full-length reply, and refuses to send it if that could pass either budget
- What each provider may be sent — one row per provider, with a box for each kind of information (numbers, name and goal, notes, tags, captions, file names). A billed provider starts with numbers only, a free one with everything. A change saves at once; **Back to the defaults** undoes it. A chat can still make its own choice under **What gets sent**. The default follows the provider's **Billed** box, not its address: a paid service reached through a tunnel on `localhost` looks local, so tick Billed on it, or it is sent everything
- Tool support — on each provider's row, **Check tool support** tests whether its default model can look things up during a reply ([details](analyst-chat.md#tools)); a chat on another model checks its own under **What gets sent**. It makes two short calls to the model, which count toward today's budget on a billed provider, and shows supported, not supported, or not checked. A check that cannot finish (the server is busy, the key is wrong) changes nothing and says why. A new address for the provider, or a change to its Billed box, clears the results
- A note on reasoning models: they spend their thinking from the provider's Max tokens. If replies end with "cut off at Max tokens", raise it on the LLM Providers tab. A reply "cut off when the context filled up" is a different limit, the model's context size, and Max tokens will not help

## ComfyUI

Server-side settings for the ComfyUI generation page, shared across all datasets (see [ComfyUI Generation](comfyui.md)). The two fields require Save; the checkbox saves when you tick it:

- Server URL — base URL of your ComfyUI server (default port 8188). **Test connection** checks reachability before saving. The server is contacted by the Crucible backend, so it must be reachable from the machine running Crucible
- Workflow folder — default folder scanned by the **Scan folder…** button on the ComfyUI page, with a **Browse…** picker; a path on the machine running Crucible
- Unload a local Strata server while ComfyUI generates — off by default. For a graphics card too small for a Strata LLM server and ComfyUI together: before each generation Strata drops its model, and loads it again by itself on the next caption or prompt request → [details](comfyui.md#setup)

## API Keys

Three credentials that used to be editable only by hand-editing `.env` and restarting:

| Key | What it unlocks |
|---|---|
| HuggingFace token | Downloading gated models — PaliGemma-2 is the one Crucible ships. Create one at [huggingface.co/settings/tokens](https://huggingface.co/settings/tokens) and accept the model's license there first |
| Gelbooru API key | A higher rate limit for Gelbooru tag lookups on the [Booru page](workspace.md#booru-tag-lookup). Safebooru needs no key |
| Gelbooru user ID | The numeric ID that goes with the API key — both are required, and with either missing lookups stay anonymous |

Each row shows where its current value comes from: **Saved here** (this page), **Inherited
from `.env`**, or **Not set**. The last four characters are shown so you can tell which key
is in use; the rest is never sent back to the browser.

- **A key saved here overrides `.env`.** If both are set, the one on this page wins — the
  status line tells you which is in effect, so a value you typed is never silently ignored.
- **Clearing goes back to `.env`.** The **Clear** button drops the override rather than
  blanking the key: if `.env` still has a value, that one takes over again and the row
  switches to *Inherited*. Leaving the field blank changes nothing at all, so you can save
  one key without disturbing the others.
- **Changes apply immediately** — no restart. A HuggingFace token takes effect for the next
  model download; a download already in progress keeps the token it started with.
- **Keys are stored unencrypted** in the local database, the same as LLM provider keys.
  Crucible has no login and its file browser can already read `.env`, so treat the machine
  running it, not the database file, as the thing to protect.

Setting them in `.env` still works and needs no change — see the API keys section of the
[README](../README.md).
