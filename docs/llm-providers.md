# LLM Providers

These two **Settings** tabs configure the AI language models Crucible connects to. **LLM Providers** stores each local server or hosted API along with its model, limits, billing flag, and image-sharing permission. **Analyst** controls what [Analyst Chat](analyst-chat.md) may spend and which data categories each provider may receive.

Click **`? Guide`** in the Settings header for a quick overview. For other tabs, see [Settings](settings.md). For captioning workflows, see [Captioning](captioning.md); for chat usage, see [Analyst Chat](analyst-chat.md).

## LLM Providers

Add, edit, or delete OpenAI-compatible API providers used for Captioning, Analyst Chat, and Look for.

### Connection and generation limits

- **Name, Base URL, and API key**: Name and Base URL are required; API key is optional (leave blank for local servers).
- **Default model**: Pick from built-in presets for common cloud APIs (Gemini, Groq, OpenAI, Together.ai), fetch live models from local servers (LM Studio, llama.cpp) with the refresh button, or type any model name.
- **Max image size**: Long edge in pixels to JPEG-downscale images before sending (minimum 128 px, no upper limit, default 1024). Never upscales smaller images.
- **Max tokens**: Maximum output tokens per response (minimum 1, no upper limit). Reasoning models spend thinking tokens from this allowance, so raise it generously for those models.
- **Context size**: Total tokens the model reads at once, used by the analyst chat's [context bar](analyst-context.md#how-full-the-context-is). Leave at `0` to auto-detect on llama.cpp, Strata (a local LLM server), and LM Studio (when loaded); the detected figure appears below the field. Remote APIs and Ollama do not report context size, so enter it manually (minimum 512). Changing the Base URL resets this to `0`.
- **Timeout**: Seconds to wait for a single response before failing (10–3600, default 300). Slow local reasoning models on large images may need more. Because each request is a single attempt, this also bounds how long **Stop** can take (Stop sends no new requests, waits for in-flight requests to finish, and saves their captions). Timeouts mark images failed and display an amber badge on Captioning plus a persistent amber line on the Logs page so you can inspect failures afterward. This timeout also bounds ComfyUI prompt generation, blueprint drafts, and prompt rewrites. In Analyst Chat it bounds only the wait for a reply to start, and values under 180 count as 180.
- **Max concurrent requests**: Images sent in parallel during captioning (1–16, default 1). Match your server's parallel slots (LM Studio parallel requests, llama.cpp `--parallel`, or vLLM); setting it higher queues requests inside their own timeout and causes timeouts. Free-tier hosted APIs may return rate-limit errors (`HTTP 429` "too many requests")—Captioning displays an amber badge, and lowering this number fixes it. Captions always save in consistent order.

### Billing, image access, and model checks

- **Billed provider (applies paid-call caps and token budgets)**: Check this for providers that charge per call; automated runs enforce LLM call caps on billed providers only. Until you explicitly check or uncheck it, it follows the Base URL—any address outside this machine (`localhost`, `127.0.0.1`, or `::1`) defaults to billed. Uncheck it for LAN servers (such as LM Studio on another PC). Once saved manually, it stays on your chosen setting.
- **Allow sending images in Analyst chat and Caption check**: Permits [caption checking](analyst.md#checking-captions-against-images) and Analyst Chat to transmit images to this provider. Defaults to on for local URLs and off for remote ones; changing the Base URL resets it to match the new URL. This toggle does not restrict the Captioning page, which sends images to whichever provider you pick.
- **Sends images badge and checks**: Providers with image sending enabled show a **Sends images** badge and two checks for their default model:
  - **Check logprobs**: Verifies the model returns token probabilities (**logprobs**) required by caption checking and Look for.
  - **Check vision**: Draws a colored shape and asks the model to name the color and shape; Analyst Chat sends images only to models that pass.
  - To test non-default models, run **Check logprobs** in **Captioning → Check captions** and **Check vision** in chat's **What gets sent**; results appear here under **Other models checked**. Checks count toward the daily budget on billed providers, and changing the Base URL or billing checkbox clears stored results.
- **Ollama panel**: Below the provider list, Ollama has its own **Max concurrent requests** setting (1–16, default 1) with a separate **Save** button. Raise it only if Ollama runs with `OLLAMA_NUM_PARALLEL` above 1.

## Analyst

Configure budgets, privacy defaults, snapshots, and tool checks for [Analyst Chat](analyst-chat.md) ([context and budget details](analyst-context.md)).

### Budgets and history limits

- **Token budgets**: Per-chat cap (default 200,000) and per-day cap (default 1,000,000; minimum 1,000 each), saved with **Save budgets**. Applies to billed providers only. Before sending, Crucible adds the prompt context to a full-length reply and blocks sending if either budget could be exceeded.
- **Notes limits**: Character caps for per-dataset notes (default 4,000) and **About me** notes (default 2,000; range 500–100,000 each), saved with **Save limits**. A single note may fill its entire limit. Because every chat sends all notes, bars below show what share of each provider's default-model context full notes would use (~4 characters per token), turning amber past 25%. Lowering a limit keeps existing over-limit notes (you can shorten or delete them, but not add more).
- **History for local providers**: Maximum conversation history sent per message to a free provider (default 24,000 tokens; range 1,500–1,000,000), saved with **Save**. Tool lookups may add as much again. Larger history helps the analyst remember earlier turns but slows local models; a smaller model context still caps it lower ([details](analyst-context.md#how-much-of-the-conversation-is-sent)).
- **History for billed providers**: Same cap for billed providers (default 6,000 tokens; range 1,500–1,000,000), saved with its own **Save**. More history increases cost per message. Both limits are estimated at ~4 characters per token.
- **Tool loop limits**: Separate rows for **Local providers** (defaults: 12 steps, 10 calls per step, 16 viewed images per reply) and **Billed providers** (defaults: 4 steps, 5 calls per step, 8 viewed images per reply), each accepting 1–10,000 and saved together with **Save loop limits**. One image lookup can request up to the reply's remaining image limit, while Crucible reserves at most 8 images up front, dynamically caps further images to what fits in the model's context, and trims remaining tool-result text to what the context leaves once a reply views more than 8 images. Each row also displays the active tool-result character/token cap derived from the history limit above (with one result capped at a quarter of the turn, so four full-size results fill a turn whatever the step limit says).
- **Reasoning models**: Thinking tokens count against **Max tokens**. If replies end with "cut off at Max tokens", raise **Max tokens** on the LLM Providers tab. If a reply ends with "cut off when the context filled up", raising **Max tokens** will not help—start a new chat or send less context.

### Privacy, snapshots, and tool support

- **Take a snapshot before each action**: On by default and saved immediately. When on, snapshot-backed [suggested actions](analyst-suggestions.md#suggested-actions) create a snapshot first (requiring versioning enabled). Turning it off lets those actions run without snapshots or versioning. Deleting duplicates always takes a snapshot because it deletes files; folder moves, label edits, caption edits, Look for, custom content-group updates, and quality threshold updates never take one.
- **CLIP text queries on CPU**: Off by default and saved immediately. Runs CLIP text encoding on CPU (`0 VRAM, ~0.6 GB extra RAM peak while running, ~0.2 GB kept afterwards on open_clip 3+`; `~3–4 GB peak / ~1.5–2 GB kept` on `open_clip 2.x`) across analyst visual search, custom content groups, and Look For—useful when a local LLM or ComfyUI already occupies your GPU.
- **Default privacy and tools per provider**: One row per provider with toggles for each category (numbers, name and goal, notes, tags, captions, file names, sources, prompts, images). Billed providers default to **numbers** only; free providers default to everything. Changes save immediately, and **Back to the defaults** resets a row. Individual chats can still override categories under **What gets sent**. Defaults follow the **Billed provider** checkbox rather than the URL—check it for paid services reached through a `localhost` tunnel so they do not receive everything.
- **Check tool support**: Tests whether each provider's default model can run [tool lookups](analyst-tools.md) during a reply (non-default models are checked inside **What gets sent** and listed under **Other models checked**). Runs two short calls (counting toward the daily budget on billed providers) and reports supported, not supported, or not checked. Failed checks (busy server, wrong key) leave prior results unchanged and explain why. Changing the Base URL or billing checkbox clears stored results.
