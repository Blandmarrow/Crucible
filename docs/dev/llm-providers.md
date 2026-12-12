# LLM providers

This file covers OpenAI-compatible provider configuration: the `/providers` CRUD router, the `OpenAIProvider` row and its masked schema, the `ml/openai_compat_captioner.py` vision client and its `openai_compat:{provider_id}:{model_name}` model id, the Settings → LLM Providers tab and the `ModelPicker` component. Providers have two consumers — the `openai_compat:` branch of the caption dispatch chain, whose failure reporting (timeouts, empty replies) is in `docs/dev/captioning/failures.md`, and the ComfyUI prompt generator in `docs/dev/comfyui/prompts.md`. The user-facing setup is `docs/llm-providers.md` § LLM Providers.

## Router

`backend/routers/providers.py`, prefix `/providers`. Registered in `main.py`. No service layer — CRUD is thin enough to live in the router.

| Endpoint | Behaviour |
|---|---|
| `GET /` | List all providers ordered by `created_at` |
| `POST /` | Create provider; 409 on duplicate name. Builds the row as `OpenAIProvider(**body.model_dump())` — the old explicit field list silently dropped `max_tokens`, and would have dropped `timeout_s` too |
| `PATCH /{id}` | Update any fields; `exclude_none=True` so omitted fields are not cleared |
| `DELETE /{id}` | Hard delete |
| `POST /{id}/probe-tools` | The analyst's tool-call probe for one model (`{model?}`, default the provider's): two real calls, the verdict stored in `tools_probe`; 502 when it reaches none. In `services/tool_probe.py`, see `docs/dev/analyst/tools.md` |
| `POST /{id}/probe-logprobs` | The caption check's logprobs probe for one model: one question about a drawn image, the verdict stored in `logprobs_probe`; 409 unless the provider may receive images, 502 when inconclusive. In `services/logprobs_probe.py`, see `docs/dev/analyst/caption-check-job.md` § The logprobs probe |
| `POST /{id}/probe-vision` | The analyst's vision check for one model: name the colour and shape of a drawn image and its background's colour, the verdict stored in `vision_probe`; 409 unless the provider may receive images, 502 when inconclusive. In `services/vision_probe.py`, see `docs/dev/analyst/images.md` § The vision check |
| `GET /{id}/models` | Calls provider's `/v1/models` endpoint via `openai.OpenAI` with a 5-second timeout and `max_retries=0` (without it the never-raises probe spends 15 s); returns `{"models": []}` on any error (provider offline, auth failure) — never raises |

## Model

`backend/models/openai_provider.py` — `OpenAIProvider` table. Fields: `id` (UUID), `name` (unique), `base_url`, `api_key` (stored plaintext), `default_model`, `max_image_px` (`ge=128`, `le=2**31 - 1` — default 1024; image is JPEG-encoded at this resolution before sending, and the ceiling is the SQLite integer bind's rather than a resolution limit, since `_encode_image` only downscales), `max_tokens` (`ge=1`, `le=2**31 - 1` — default 2048; the ceiling is the SQLite integer bind's, not a model limit, and exists so an absurd value is a 422 rather than an `OverflowError` out of the commit), `timeout_s` (10–3600 s, default 300), `max_concurrent` (1–`MAX_CONCURRENT_REQUESTS` = 16, default 1; how many caption requests a job keeps in flight to this provider, migration `e4b9c2d6f1a3`, see `docs/dev/captioning/jobs.md` § Requests in flight), `billed` (nullable bool, no default), `context_tokens` (nullable int; the typed context size, see below), `created_at`.

`context_tokens` is how many tokens one request may hold, typed by the user for the analyst chat's context meter (migration `a8d3f6c2e1b7`). NULL means detect it from the server (`services/context_window.py`, `docs/dev/analyst/sending.md` § The context window). Since `PATCH` uses `exclude_none`, 0 is how a request asks for NULL: the route maps it, Create stores it as NULL too, and 1–511 is a 422 (`MIN_CONTEXT_TOKENS`). `PATCH` resets it to NULL when the address changes unless the same edit sets one, and drops the provider's cached sizes. `GET /providers/{id}/context-window?model=` returns the detection for the model or the provider's default.

`billed` records whether calls cost money, for the automated-run cap on paid LLM calls (M6 §5). NULL means "follow `_is_remote`", which wrongly counts a LAN LM Studio as paid, so remote is only the default. `schemas.openai_provider.provider_is_billed(row) -> bool` is the one resolver (`billed` if not NULL, else `_is_remote(base_url)`); call it rather than reading either alone. `PATCH` uses `exclude_none`, so `billed` can be set true/false but not cleared back to NULL. Migration `c8e4a6b2d0f7`. The Settings checkbox leaves `billed` unsent until touched, so an untouched provider stays NULL.

## Schema

`OpenAIProviderOut.from_orm_row` is the remaining hand-maintained field list (the create path was fixed by the `**model_dump()` splat above) — a column added to the model and the schema but forgotten there fails *silently*, leaving the field at its default. `OpenAIProviderOut` masks the API key (last 4 chars visible) and adds a computed `is_remote: bool` and `is_billed: bool` (`provider_is_billed`), with the raw `billed` beside them (all three are in `from_orm_row`'s list). The analyst's `analyst_privacy` override and the computed `analyst_privacy_effective` are in the list too; they are covered in `docs/dev/analyst/chat.md` § Privacy: three layers. So is `tools_probe`, the analyst's tool-call verdict per model (migration `bcbc83198eb1`), which `PATCH` clears with the chats' privacy when the address or whether it bills changes (`docs/dev/analyst/tools.md`). The caption check adds `send_images` (raw, nullable) beside the computed `sends_images` (`provider_sends_images`: the raw value, else not `is_remote`), which `PATCH` resets to NULL when the address changes unless the same edit sets it, and `logprobs_probe`, cleared with `tools_probe` (migration `c7e5b2a9d4f1`, `docs/dev/analyst/caption-check-job.md` § The logprobs probe). `context_tokens` is in the list as well. `is_remote` is true when the base URL hostname is not `localhost`/`127.0.0.1`/`::1`; `is_billed` is the explicit `billed` setting, else `is_remote`. Remote providers show a warning banner in the CaptioningPage and Settings form.

## Captioner

`ml/openai_compat_captioner.py` — `caption_image(image_path, base_url, api_key, model_name, style, custom_prompt, max_px, max_tokens, target_w, target_h, timeout_s, client=None)`. Encodes the image as JPEG base64 (after `preprocess_for_caption` and optional `max_px` downscale) on the default pool, then sends it with `await client.chat.completions.create` and an `image_url` content block. Not tracked by `model_manager`.

- **One client per job** (M10 T2). `make_client(base_url, api_key, timeout_s)` builds the `AsyncOpenAI` a caption job sends every request on, with the provider's `timeout_s` and `max_retries=0` (PM-023); the router opens it once per job and closes it after the last request settles. It returns None, logging, when the `openai` package is missing, as in CI. `caption_image` without a `client` builds one for that call and closes it. The SDK is built on `httpx2`, so no `httpx` transport can fake it: tests replace `make_client` (`docs/dev/backend-tests.md`).
- **`_caption_text(resp, model_name)` inspects `finish_reason`** before returning: an empty stripped content logs a warning naming the model, the `finish_reason` and whether a `reasoning_content` field was present (a provider extension the SDK carries as an extra field, hence `getattr`), pointing at Max tokens — LM Studio returns exactly that shape when a reasoning model spends its whole budget thinking; non-empty content with `finish_reason == "length"` logs that the caption is truncated. Both are logs only — it still returns `""`, and the router owns the failure (see `docs/dev/captioning/failures.md` § Empty captions).

## Local servers and the GPU

A local provider whose `/health` says it is Strata can be unloaded around ComfyUI work; LM Studio and Ollama models are unloaded after a run's LLM stages. Both live in `backend/services/run_service.py`'s `_free_llm`; the Strata side is `docs/dev/comfyui/gpu-handoff.md`.

## Model ID format in captioning

`openai_compat:{provider_id}:{model_name}`. The router splits on `:` with `maxsplit=2` to recover `provider_id` and `model_name`. If `model_name` is empty, `openai_provider.default_model` is used.

## Settings UI

Settings page → "LLM Providers" tab. Add/edit/delete providers. `Max tokens`, `Timeout` and `Max concurrent requests` are `NumberField`s, not sliders: a `type="range"` cannot express "no upper bound", and its `max={16384}` *was* the ceiling users hit. Each field's bounds live in the `clamp` callback it passes — including `max_tokens`' `2 ** 31 - 1`, which mirrors the schema's `le` rather than adding a `max` attribute. The "Default model" field uses `ModelPicker` (preset dropdown for well-known cloud APIs; fetch button for local servers). Provider mutations also invalidate `["captioning-models"]` so CaptioningPage model list updates immediately. Below the providers sits an **Ollama** panel with one field, `ollama_max_concurrent` (Ollama has no provider row; `docs/dev/settings.md`), saved on its own button through the thresholds mutation.

## `ModelPicker` component

`frontend/src/components/providers/ModelPicker.tsx`: Props `{ value, onChange, providerId?, baseUrl?, placeholder?, emptyLabel? }`. `emptyLabel` makes blank a real choice, always offered under that label (the analyst chat's "Provider default (…)", `docs/dev/analyst/chat-settings.md` § Controls that save as you use them); without it, blank is only the "— select model —" prompt. On mount with `providerId`, auto-fetches models via `providersApi.fetchModels(providerId)`. Computes `presets = getPresetsForUrl(baseUrl)` from `providerPresets.ts`. When both are empty: plain text input. When either has entries: `<select>` with a "Custom…" sentinel + optional text input below for custom entry. When `value` is not in the list, the select shows "Custom…" and the text input is pre-filled. Explicitly selecting "Custom…" sets local `showCustom: bool` state so the text input appears even when the current value is a known model; selecting any list item resets it. A `useEffect` on `[value, allModels]` also resets `showCustom` whenever `value` becomes a known model (e.g. parent switches providers and passes a new default), preventing the select from staying stuck on "Custom…" after an external value change. A refresh button (↻) allows manual re-fetch. `fetchError` shows a muted "Could not reach provider" message on empty result.
