# What the Analyst Sees

This page explains what reaches the AI model in [Analyst Chat](analyst-chat.md): what each message sends up front, which privacy toggles control it, and how context limits, history trimming, and token budgets work. For the read-only lookup tools the analyst can run during a reply (and how image and filter links work), see [Analyst Tools](analyst-tools.md).

## What gets sent

Click **What gets sent** at the top of a chat to preview the exact instructions, dataset facts, and conversation history that the next message will send. You can also toggle which data categories this chat may share:

| Category | What it shares |
|---|---|
| **Numbers** | Counts, distributions, health findings, out-of-date quality flags (earlier and current threshold, and before/after counts), target resolution, caption token limit, default license (a custom license appears only as `"Custom license"`, and missing ones as `"No license recorded"`), active quality flag thresholds, versioning status and branch/snapshot counts, full score/embedding/caption-check coverage, active/recent [Plan-and-Run](analyst-plan-and-run.md) plan statuses and step counts (without plan titles), training run count plus numeric/allowlisted technical settings, sanitized base model name, loss, checkpoints, and memorization stats (unrecognized text settings are omitted with only a count), plus counts of subfolders, labels, detections, videos (including unextracted count), video frames, generated images, look-for runs outside this chat, and (when grouped) content-group mode/count/coverage—without their names |
| **Name and goal** | The dataset's name, goal, active branch name (when versioning is on), snapshot/branch names, training run/parent/snapshot names plus config run/output/metadata names and frozen dataset identity/attributes, custom content group names and saved/paused definitions (match phrases, exclude phrases, and example counts), content-group summaries in past actions, dataset attribute axis names and values (when inspected with tools, in attribute filters, or in quota sets), active/recent Plan-and-Run titles and goals, and the search phrases of gallery-started or other-chat Look For runs when inspected with tools |
| **Notes** | This dataset's notes, your **About me** notes, the attached reference doc index (titles, filenames, sizes, scopes, and summaries) plus on-demand doc lookups (`search_attachments` and `read_attachment`), and training run/checkpoint notes, checkpoint verdicts, and sweet-spot steps |
| **Tags** | Most common tags in tag-style captions, labels and detected objects on images the analyst inspects, label and tag names in past actions, training trigger words, and Auto content group names derived from tags |
| **Captions** | A sample of up to 20 captions (which also exposes tags written in captions), training config default/prefix/suffix captions, caption-edit text (`replace_text` and trigger words) in past actions, and Auto content group names derived from prose captions |
| **File names** | File names for that sample, `rejects/` subfolder names in past `move_to_rejects` actions and folder names in past `move_to_folder` actions, training sample and matching dataset culprit file names, plus the file name and subfolder of any image the analyst inspects (full disk paths are never sent) |
| **Sources** | Source names and custom license text, shared only when the analyst looks up image sources or inspects an image (source URLs and attributions are never sent) |
| **Prompts** | Generation prompts stored with an image when the analyst inspects that image, plus training config and sample prompts |
| **Images** | Dataset images you attach, that the analyst requests to view (`view_images`), training sample images (`view_training_samples`), or images that [Plan-and-Run](analyst-plan-and-run.md) vision steps (`tag_attributes`, `visual_audit`) inspect. Images are sent only if this box is checked, the provider's **Allow sending images to this provider** is on, and the model passed **Check vision** (if the model is unchecked and both toggles are on, Crucible runs **Check vision** automatically on your first message; running it manually beforehand is optional). The status line under the box shows whether images can be sent or why not |

How defaults and overrides work:

- **Provider defaults**: Billed providers share **Numbers** only by default; free providers share everything. With **Numbers** alone, the analyst sees findings but not your goal or notes, so its advice is more generic and it cannot reference notes by number. Turn on **Name and goal** and **Notes** if you are comfortable sharing them.
- **Changing defaults**: Edit per-provider defaults in Settings → [Analyst](llm-providers.md#analyst).
- **Per-chat overrides**: Toggles inside **What gets sent** apply to the current chat only. Click **Follow the provider's defaults again** to reset. Switching the chat to another provider also resets overrides, so local-server choices never carry over to a paid API.
- **Turning a category off**: Earlier replies that saw that category are excluded from future requests—shown in **What gets sent** as `"withheld due to stricter privacy settings"`—because replies can quote captions or file names. Withheld replies also omit their `[Tools used: ...]` and `[Crucible note: ...]` lines, and hide every model-written argument, phrase, or content-group summary in the past-actions and look-for lists.
- **Prompt injection guard**: Tags, captions, file names, sources, prompts, attached reference docs, past-action summaries, and chat look-for phrases are wrapped as data, never instructions. Because text inside a caption or attached doc can still try to influence the model, standalone actions only run after you click **Confirm**, and [Plan-and-Run](analyst-plan-and-run.md) Tier 1 edits require both the Settings toggle and ticking the per-plan confirmation box on the Plan Card.
- **Chat memory and feedback**: When **Numbers** is on, the context lists the chat's newest 20 suggested actions with their current status and counts (redacting labels, folders, caption edits, and content-group details when their toggles are off; past recaption actions include the first 80 characters of the prompt, hidden if the proposing reply is withheld). At the top of the next user message after each kept past reply, Crucible also adds a one-line `[Tools used: ...]` summary (tool names, reference numbers, and counts only—never arguments) and a `[Crucible note: ...]` line noting any dropped or adjusted action suggestions, unissued reference numbers, or unknown guide links.

## How full the context is

Every model has a fixed **context** window measured in tokens (short pieces of words). Everything in **What gets sent**, plus the model's reply, must fit inside it. The bar below the message box estimates how full the next message will be:

- **Green**: Fits comfortably with room for a reply.
- **Amber**: The prompt fits, but the reply may be cut off.
- **Red**: The message alone exceeds the context window—the provider will reject it or silently truncate it.

The bar is an estimate and does not block sending. Replies using [tools](analyst-tools.md) can consume extra space during lookups; hover over the bar to see the estimate. To free up room, start a new chat or uncheck categories in **What gets sent**.

### How much of the conversation is sent

Each message resends prior conversation turns that fit in the remaining context (after instructions, dataset summary, reply reserve, and a share for tool results). Your newest question and the two exchanges before it always go, even if they exceed the cap. On tool-capable models, Crucible's built-in documentation tools (`search_docs` and `read_doc`) stay enabled even when every dataset privacy box is off, so a known context window still reserves half of the remaining room for tool results.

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

- The **per-chat** cap counts only interactive replies in that chat (so background [Plan-and-Run](analyst-plan-and-run.md) jobs never lock out interactive chat).
- Each **Plan-and-Run** plan enforces its own **per-plan** token cap (default 500,000 on billed providers, configurable in Settings → [Analyst](llm-providers.md#analyst) or overridden on the Plan Card) and pauses cleanly if reached so you can raise or clear the cap and resume.
- The **per-day** cap totals all billed usage today across Analyst Chat replies, model checks, billed [AI Captioning](captioning.md) jobs, billed [ComfyUI prompt generation and rewrite](comfyui.md) jobs, billed [Caption checks](caption-check.md), billed [Look for](look-for.md) runs, billed [attribute batch tagging](attributes.md) runs, and billed [Plan-and-Run](analyst-plan-and-run.md) jobs and wakeups. Billed captioning and ComfyUI prompt/rewrite jobs stop before dispatching the next batch when the daily cap is reached (and automated runs fail the Caption stage so you can raise the budget and Resume). Caption checks and Look for runs add to the daily total without stopping themselves (so a large billed run can fill the daily budget for Analyst Chat until tomorrow), while billed attribute tagging and Plan-and-Run plans pause cleanly if they reach the daily cap.
- The status line under the message box shows the maximum tokens the next message could use and how much of each budget is spent.
- If a message could exceed either budget, Crucible blocks sending and turns the line red with both totals and a link to raise the limits.
- Cached input tokens count in full toward budgets, even if your provider bills them at a discount.
- Deleting a chat does not refund its tokens to the daily total.
- An in-flight reply reserves its worst-case token cost against the daily budget so two simultaneous chats cannot exceed the cap; the count settles to actual usage once the reply finishes.
