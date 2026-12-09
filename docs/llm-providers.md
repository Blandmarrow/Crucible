# LLM Providers

The two Settings tabs for the AI language models Crucible talks to. **LLM Providers** is
where you add each server or hosted API, and the settings that belong to one provider:
its model, its limits, whether it is billed and whether it may be sent your images.
**Analyst** sets what the [analyst chat](analyst-chat.md) may spend, and what each provider
may be sent.
The other Settings tabs are in [Settings](settings.md). Captioning with a provider is in
[Captioning](captioning.md), and the chat itself in [Analyst Chat](analyst-chat.md).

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
