# The context window

How many tokens one request may hold: server detection, the typed size, and the two
overflow endings (`context` and `context_full`). The chat uses it for the composer's meter
([chat-stream.md](chat-stream.md) § The context meter), for the wording of a reply that
outgrew it, and to size the history and tool results ([chat-history.md](chat-history.md) § Sizing to the
window). Nothing refuses a send because of it: the estimate is characters ÷ 4, and a
typed size can be stale (the user's ruling of 2026-12-08). The send path that uses it is
[sending.md](sending.md), the provider column and routes are
[../llm-providers.md](../llm-providers.md), and the family hub is
[../analyst.md](../analyst.md).

An attached or viewed image counts at `analyst_images.image_tokens_for(provider, model)` (measured during Check vision, else `IMAGE_TOKENS` / upward-scaled above 1024 px) in every estimate here, never its base64: [images.md](images.md) § The payload and [images-chat.md](images-chat.md) § Attachments.

## Where things live

- `backend/services/context_window.py`: `detect`, the metadata probes, and the cache (`forget`).
- `backend/models/openai_provider.py` (`OpenAIProvider.context_tokens`): the user's typed
  size, its 0-to-NULL mapping and address-change reset in `backend/routers/providers.py`.
- `backend/ml/chat_stream.py` (`is_context_overflow`): classifying a server's overflow
  refusal before or during the stream.
- `backend/services/chat_runner/budgets.py` (`length_ending`): distinguishing `context_full` from
  Max tokens.

## Where the size comes from

`services/context_window.detect(provider, model)` never raises, and asks only metadata
routes, so nothing it does loads a model:

1. The provider's typed `context_tokens` (Settings → LLM Providers → Context size). NULL
   means detect; the API takes 0 for that, since PATCH drops a None. An address change
   clears it unless the same request sets one, as `send_images`.
2. LM Studio's `/api/v0/models` entry for the model: `loaded_context_length` while loaded,
   else `not_loaded`. Its `max_context_length` is the *trained* maximum (1,048,576 for a
   Qwen 4 on 2026-12-08), never what is loaded, and is never read.
3. The model's own `{base_url}/models` entry: `meta.n_ctx` (Strata; llama.cpp's own `meta`
   has only `n_ctx_train`, never read), `max_model_len` (vLLM), `context_length` (Strata, and
   remote catalogues in OpenRouter's style).
4. `/slots` (one slot's `n_ctx`), then `/props` (`default_generation_settings.n_ctx`), from
   llama.cpp or Strata. One request gets one slot, and llama.cpp splits `-c` across
   `--parallel` slots.

The per-model answers come before the server-wide ones: llama-swap in front of several
models reports in `/slots` whichever is loaded. **`/health` is never read.** Strata's
`max_context` there is a configured ceiling, and once said 65,536 where every other route
said 131,072. Most remote APIs answer none of these, so they are `unknown` until a size is
typed; the probes go to the provider's own host with its key, as its chat requests do.
Ollama is left to the typed size too: it was not running to check `/api/ps` against, and it
silently cuts a long prompt rather than refusing it, so the meter is its only warning.

The four probes run at once, 2 s each, through `run_service._LLM_TRANSPORT`. The answer is
cached per provider, address and model, since the preview asks on every settled keystroke:
30 s when found, 5 minutes when the server answered but gave no size, and 10 s when nothing
answered at all, since a server not running yet is not one that reports nothing. A
provider's PATCH drops its entries (`forget`). The send asks before it stores anything:
an await between storing the reply row and registering its run would let a chat delete
find no run to stop.

## `context`: a refused overflow

`chat_stream.is_context_overflow` reads the error's
message, `code` and `type` for a fixed list of phrases (llama.cpp's
`exceed_context_size_error`, Strata's "exceeds the context window", OpenAI's
`context_length_exceeded` and "maximum context length", LM Studio's "greater than the
context length", Gemini's "input token count … exceeds the maximum"). The SDK's text is the
message alone, so the code and type must be read too. It is applied to a failure before the
stream opens and to one mid-stream, since LM Studio sends its overflow after accepting the
request. The stored detail names the request's estimate and the window when known, then
keeps the server's own words. `_classify` is unchanged for captioning.

## What the servers did

Measured on 2026-12-08 (each guessed phrase for Strata and LM
Studio missed, which is why a new server's wording needs a live check):

| Server | Request over the window | Request that fits, reply that does not |
|---|---|---|
| Strata (Qwen 4 35B-A3B, window 32,768) | 400 before the stream: "request exceeds the context window: prompt (40026 tokens) leaves no room to answer in the context (32768); requests are never truncated", type `invalid_request_error`, no code | Streams, then `length` at 31,044 in + 1,716 out = 32,760, under Max tokens 4,096 |
| LM Studio (Gemma 4 E4B loaded at 4,096, `parallel: 4`) | An error mid-stream with no status: "The number of tokens to keep from the initial prompt is greater than the context length (n_keep: 6020>= n_ctx: 4096)…" | `length` at 3,039 + 1,057 = 4,096: one request gets the whole window despite the parallel slots |

Strata's window had moved from 131,072 to 32,768 between two checks that day, every route
agreeing each time, which is why a found size is cached for 30 s only.

## `context_full`: a reply the context cut off

Max tokens and a full context both end a
reply at `finish_reason: "length"`. `chat_runner.length_ending` tells them apart by the
reply's own size: one that wrote under 95% of Max tokens (`MAX_TOKENS_SHARE`) did not
spend it. With the window known, the request and reply reaching the same 95% of it is `context_full`, said
for certain; falling well short of it is `length` again, blamed on the server's own cap on a
reply (llama.cpp's `-n`, a model's limit below Max tokens), since a new chat would not help.
With no window known it is `context_full`, hedged with "probably". With estimated usage it
stays `length`, naming both causes.

## Tests

`backend/tests/test_context_window.py` covers the context window: the detection order,
LM Studio's loaded and trained sizes, `/health` never read, the cache and `forget`, the
typed size's 0 rule and address reset, the preview's states, and the two endings against
the fake's `[[fake:overflow]]` and `[[fake:context-full]]`.
