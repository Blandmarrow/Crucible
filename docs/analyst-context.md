# What the Analyst Sees

This page explains what reaches the AI model in [Analyst Chat](analyst-chat.md): what each message sends up front, which privacy toggles control it, what the analyst can look up with tools, and how context limits, history trimming, and token budgets work.

## What gets sent

Click **What gets sent** at the top of a chat to preview the exact instructions, dataset facts, and conversation history that the next message will send. You can also toggle which data categories this chat may share:

| Category | What it shares |
|---|---|
| **Numbers** | Counts, distributions, health findings, target resolution, caption token limit, default license (a custom license appears only as `"Custom license"`, and missing ones as `"No license recorded"`), active quality flag thresholds, versioning status and branch/snapshot counts, full score/embedding/caption-check coverage, plus counts of subfolders, labels, detections, videos (including unextracted count), video frames, generated images, look-for runs outside this chat, and (when grouped) content-group mode/count/coverage—without their names |
| **Name and goal** | The dataset's name, goal, active branch name (when versioning is on), snapshot/branch names, custom content group names and saved/paused definitions (match phrases, exclude phrases, and example counts), content-group summaries in past actions, and the search phrases of gallery-started or other-chat Look For runs when inspected with tools |
| **Notes** | This dataset's notes and your **About me** notes |
| **Tags** | Most common tags in tag-style captions, labels and detected objects on images the analyst inspects, label and tag names in past actions, and Auto content group names derived from tags |
| **Captions** | A sample of up to 20 captions (which also exposes tags written in captions), caption-edit text (`replace_text` and trigger words) in past actions, and Auto content group names derived from prose captions |
| **File names** | File names for that sample, `rejects/` subfolder names in past `move_to_rejects` actions and folder names in past `move_to_folder` actions, plus the file name and subfolder of any image the analyst inspects (full disk paths are never sent) |
| **Sources** | Source names and custom license text, shared only when the analyst looks up image sources or inspects an image (source URLs and attributions are never sent) |
| **Prompts** | Generation prompts stored with an image, shared only when the analyst inspects that image |
| **Images** | Dataset images you attach or that the analyst requests to view. Images are sent only if this box is checked, the provider's **Allow sending images in Analyst chat and Caption check** is on, and the model passed **Check vision**. The status line under the box shows whether images can be sent or why not |

How defaults and overrides work:

- **Provider defaults**: Billed providers share **Numbers** only by default; free providers share everything. With **Numbers** alone, the analyst sees findings but not your goal or notes, so its advice is more generic and it cannot reference notes by number. Turn on **Name and goal** and **Notes** if you are comfortable sharing them.
- **Changing defaults**: Edit per-provider defaults in Settings → [Analyst](llm-providers.md#analyst).
- **Per-chat overrides**: Toggles inside **What gets sent** apply to the current chat only. Click **Follow the provider's defaults again** to reset. Switching the chat to another provider also resets overrides, so local-server choices never carry over to a paid API.
- **Turning a category off**: Earlier replies that saw that category are excluded from future requests—shown in **What gets sent** as `"withheld due to stricter privacy settings"`—because replies can quote captions or file names. Withheld replies also omit their `[Tools used: ...]` and `[Crucible note: ...]` lines, and hide every model-written argument, phrase, or content-group summary in the past-actions and look-for lists.
- **Prompt injection guard**: Tags, captions, file names, sources, prompts, past-action summaries, and chat look-for phrases are wrapped as data, never instructions. Because text inside a caption can still try to influence the model, the analyst can only suggest actions and never run them automatically.
- **Chat memory and feedback**: When **Numbers** is on, the context lists the chat's newest 20 suggested actions with their current status and counts (redacting labels, folders, caption edits, and content-group details when their toggles are off; past recaption actions include the first 80 characters of the prompt, hidden if the proposing reply is withheld). At the top of the next user message after each kept past reply, Crucible also adds a one-line `[Tools used: ...]` summary (tool names, reference numbers, and counts only—never arguments) and a `[Crucible note: ...]` line noting any dropped or adjusted action suggestions or unissued reference numbers.

## Tools

A model that passes **Check tool support** can look up details on demand while answering instead of relying only on the up-front summary. Settings → [Analyst](llm-providers.md#analyst) checks each provider's default model; a chat using another model checks it inside **What gets sent**.

The analyst can look up:

- Full details for a single finding, including dismissed findings.
- Captions behind a finding or a numbered filter from the chat (20 at a time, paginated).
- Exact image counts for a filter—covering resolution, file size, megapixels, aspect ratio, format, one or more combined score ranges, quality flags, caption length (tokens or words), labels (any, all, or unlabeled), detections (class, confidence, count, mask coverage), licenses, subfolders, rejects, active content groups (including most/least typical 25%), and caption check status—plus narrowing an existing numbered filter from the chat with additional conditions.
- Full metadata for one image: dimensions, caption, scores, quality flags, edits, labels, detections, source, license, and generation prompts.
- Tag counts, or tags matching a search term.
- Counts and summaries grouped by subfolder, label, detected object, in-place edit, captioning model, source video (including unextracted videos with 0 frames), content groups (active Auto and Custom groups plus saved or paused custom group definitions—clearly framed as CLIP-estimated with coverage, staleness, and clickable `[[filter:N]]` links; Custom names, match phrases, and exclude phrases are shared only when **Name and goal** is on), recent Look For runs across gallery and chat (with clickable `[[filter:N]]` links for both matches and non-matches), score spread (`min / p10 / median / p90 / max` per score column alongside aesthetic model mix and style similarity mode), duplicate groups (with clickable `[[image:N]]` links to inspect directly), or signs of AI generation (generator metadata or a synthetic license—a lower bound, since metadata is often stripped).
- Fast, read-only CLIP visual search over stored embeddings (`search_visual`) using match phrases, optional exclude phrases, and/or numbered example images from the chat—optionally narrowed to an existing numbered filter—returning vector coverage, match count, top matches, and up to 4 borderline hits to verify with image lookups, without modifying saved content groups. It also saves the full match as a fixed `[[filter:N]]` set that can be linked in the Gallery, narrowed with filters, and acted on.
- Read-only CPU near-duplicate search over stored CLIP embeddings (`find_near_duplicates`, up to 25,000 images per comparison pool)—optionally narrowed to an existing numbered filter, with adjustable similarity threshold (`0.50`–`1.0`, default `0.96`), optional already-flagged inclusion, optional cross-video matching (`across_videos`), and keep-selection (`blur_score`, `aesthetic_score`, `resolution`, or `earliest`). It groups near-duplicates, reports missing vectors, largest group size, chaining drift, and sample groups with advisory pHash distances, and saves two fixed `[[filter:N]]` sets (extra copies and all group members) that can be opened in the Gallery, inspected, or labeled without modifying quality flags.
- Combined image-set builder (`make_set`) over numbered filters from the chat (`all_of`, `any_of`, and `none_of`), with optional ranking by 1–3 score columns (averaged by percentile) or deterministic random shuffling, and optional slicing by count (`take`) or percentage (`take_percent`) overall or per folder, video, label, or active content group. When a plain `all_of` fits in one Gallery filter, Crucible returns a live filter; otherwise it saves a fixed `[[filter:N]]` set.
- Counts by source and license (including the dataset default for images without their own license, and images in `rejects/`).
- Dataset branches and snapshots, plus what changed between a snapshot and the live dataset (or between any two snapshots).
- Dataset images themselves (default up to 16 per reply on local providers and 8 on billed providers, adjustable in Settings → [Analyst](llm-providers.md#analyst), fewer when the context is nearly full; a single lookup can request up to the reply's remaining allowance)—by image number, or sampled from a finding, a filter, or the whole dataset. Requires **Numbers**, **Images**, the provider's **Allow sending images in Analyst chat and Caption check**, **Check vision**, and **Check tool support**. If vision has not been checked yet, a **Check vision** button appears under the **Images** box.

How tool lookups behave:

- **Transparency**: Every lookup appears above the reply (for example, `Read captions for low_resolution`). Click it to inspect the exact data returned.
- **Privacy rules**: The **What gets sent** toggles govern lookups too, and the dialog lists available lookups under **Enabled tools**. With **Captions** off, captions cannot be read. Text searches need both **Captions** and **File names**. Looking up an image by name or filtering by subfolder needs **File names**; filtering by label or detection needs **Tags**; filtering by a custom license needs **Sources** (built-in licenses need only **Numbers**); filtering by an active content group name needs **Name and goal** (for Custom groups) or **Tags** / **Captions** (for Auto groups), while **Other / Unmatched**, **Group N**, or a content-group filter number from a breakdown needs only **Numbers**. Grouping a `make_set` slice by folder or video (`per="folder"` / `"video"`) needs **File names**, grouping by label (`per="label"`) needs **Tags**, and grouping by content group (`per="content_group"`) needs only **Numbers**. A fixed image set remembers the privacy categories used to build it and is refused when any of them is turned off. Read-only visual search and near-duplicate search need only **Numbers** (file names on their hits follow **File names**, and scoped sets inherit the privacy categories of their source filter). Single-image lookups omit disabled fields and report what was withheld. With **Sources** off, source lookups still count built-in licenses but omit source names and custom license text. When you attach a gallery filter yourself, its description is sent with your message like typed text, with a warning in the composer and **What gets sent** if it names a disabled category.
- **Limits**: Each reply follows the **Tool loop limits** in Settings → [Analyst](llm-providers.md#analyst) (by default up to 12 lookup steps and 10 calls per step on local providers, or 4 steps and 5 calls per step on billed providers), plus the turn's tool-result character cap (sized from the history limit, with each result capped at a quarter of the turn). **What gets sent** displays the active limits for the chat, and every step counts toward token budgets. At a limit, the analyst is told to answer from what it has already found.
- **Compatibility**: Models that have not passed **Check tool support** chat without tools. Models tested during development—such as Qwen 4 35B-A3B, Qwen 3.8 27B, Qwen 3.8 Flash, Gemma 4 12B, and Gemini 2.5 Flash—pass the check (see [Choosing a model](analyst-chat.md#choosing-a-model)).

### Images and filters in a reply

Each image and filter returned by a lookup gets a reference number that lasts for the entire chat, so later replies can link back to earlier lookups:

- **Images** appear as small thumbnails labeled `image 4`; click one to open the image beside the chat. Removed images show as `gone`.
- **Filters** appear as live links such as `12 images · uncaptioned · Open in gallery`, opening that exact filter beside the chat. Crucible writes the label and count itself, so links always match what they open. Made-up numbers stay plain text.

## How full the context is

Every model has a fixed **context** window measured in tokens (short pieces of words). Everything in **What gets sent**, plus the model's reply, must fit inside it. The bar below the message box estimates how full the next message will be:

- **Green**: Fits comfortably with room for a reply.
- **Amber**: The prompt fits, but the reply may be cut off.
- **Red**: The message alone exceeds the context window—the provider will reject it or silently truncate it.

The bar is an estimate and does not block sending. Replies using [tools](#tools) can consume extra space during lookups; hover over the bar to see the estimate. To free up room, start a new chat or uncheck categories in **What gets sent**.

### How much of the conversation is sent

Each message resends prior conversation turns that fit in the remaining context (after instructions, dataset summary, reply reserve, and a share for tool results). Your newest question and the two exchanges before it always go, even if they exceed the cap.

Older turns are trimmed first—and listed in **What gets sent** as `"omitted for length"` alongside what set the limit. Crucible drops older turns in batches (roughly one third of the history cap at a time) rather than one message per turn so prompt caching stays effective (see [What a message costs to resend](#what-a-message-costs-to-resend)).

History caps (estimated at ~4 characters per token):

- **Free provider (known context)**: Fits within model context up to **24,000 tokens** by default (long histories slow local models). Adjust under **History for local providers** in Settings → [Analyst](llm-providers.md#analyst).
- **Billed provider**: Up to **6,000 tokens** by default, since you pay to resend history on every turn. Adjust under **History for billed providers**.
- **Free provider (unknown context)**: Defaults to **6,000 tokens**.

Crucible queries the server automatically for context size on llama.cpp, Strata (a local LLM server), and LM Studio (once loaded). Most remote APIs and Ollama do not report it, so set **Context size** manually in Settings → [LLM Providers](llm-providers.md#llm-providers).

### What a message costs to resend

Models have no memory between requests, so every turn resends instructions, dataset facts, and conversation history. Many providers reduce cost and latency with **prompt caching**: when a new request begins with the same prefix as the previous one, the server reuses that work (often at a lower rate on billed APIs, and with faster replies on local servers).

Crucible orders the payload to preserve the cached prefix:

1. Static instructions first.
2. Dataset name, goal, and notes next.
3. Counts and findings after that (which update when the dataset changes).
4. Conversation history last, trimmed in batches so the prefix does not shift on every message.

When a provider reports cache hits, the token summary under a reply displays them (for example, `4,120 in (3,900 cached) · 180 out`). Strata reports cached tokens; Gemini's OpenAI-compatible endpoint does not, so a missing cached count does not necessarily mean caching was skipped. Editing the dataset, changing **What gets sent**, or dropping a history batch starts a fresh prefix on the next message.

## Budgets

Billed providers enforce two token budgets set in Settings → [Analyst](llm-providers.md#analyst): one **per chat** and one **per day**. Free providers have no token budgets.

- The status line under the message box shows the maximum tokens the next message could use and how much of each budget is spent.
- If a message could exceed either budget, Crucible blocks sending and turns the line red with both totals and a link to raise the limits.
- Cached input tokens count in full toward budgets, even if your provider bills them at a discount.
- Deleting a chat does not refund its tokens to the daily total.
- An in-flight reply reserves its worst-case token cost against the daily budget so two simultaneous chats cannot exceed the cap; the count settles to actual usage once the reply finishes.
