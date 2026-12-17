"""How many tokens one request to a provider's model may hold: the analyst chat's context
meter and the wording of a reply that outgrew it (M12).

`detect(provider, model)` answers, and never raises. The user's typed size
(`OpenAIProvider.context_tokens`) wins; otherwise the server is asked, through metadata
routes only — nothing here loads a model or generates a token:

1. **LM Studio's `/api/v0/models`**, the model's entry: `loaded_context_length` while it is
   loaded. An entry that is not loaded is `not_loaded`, since LM Studio loads a model at
   whatever size its settings say only when a request arrives. Its `max_context_length` is
   the model's *trained* maximum (1,048,576 for a Qwen 4 measured on 2026-12-08), not what
   is loaded, and is never read.
2. **The model's own `{base_url}/models` entry**: `meta.n_ctx` (Strata; llama.cpp's own
   `meta` carries only `n_ctx_train`, which is never read), `max_model_len` (vLLM),
   `context_length` (Strata, and remote catalogues in OpenRouter's style). Never a
   `max_*_length`, which LM Studio uses for the trained maximum.
3. **`{root}/slots`**: one slot's `n_ctx`, from llama.cpp or Strata. llama.cpp splits its
   `-c` across `--parallel` slots, and one request gets one slot.
4. **`{root}/props`**: `default_generation_settings.n_ctx`, a slot's size as well.

The per-model answers come first: a server that swaps models (llama-swap in front of
Strata) reports in `/slots` whichever model is loaded, which need not be the chat's.
**`/health` is never read**: Strata's `max_context` there is a configured ceiling, and
once said 65,536 where every other route said 131,072.

Most remote APIs report none of this, so there the answer is `unknown` until the user
types a size; one whose `/models` lists `context_length` is read. The probes go to the
provider's own host, with its key, as its chat requests do (httpx follows no redirect).
They run at once, each with a short timeout, and the answer is cached per provider,
address and model, since the chat's preview asks on every settled keystroke: a size for
30 s, "reports none" for 5 minutes, and "did not answer at all" for 10 s, so a server
started a moment later is found. A provider's update clears its entries (`forget`).

All requests go through `run_service._LLM_TRANSPORT` (via `llm_server._transport`), so
the autouse test fixture that refuses every LLM-server call covers this module too.
See docs/dev/analyst/sending.md § The context window.
"""
from __future__ import annotations

import asyncio
import logging
import time
from dataclasses import dataclass
from typing import Literal

import httpx

from backend.services.llm_server import _headers, _transport, server_root

logger = logging.getLogger(__name__)

Source = Literal["typed", "server", "not_loaded", "unknown"]

PROBE_TIMEOUT_S = 2.0
# How long an answer is reused. A size the server gave can change when the user reloads
# the model, so it is kept briefly; "the server says nothing" is kept longer, so a remote
# API is not asked four questions on every keystroke.
FOUND_TTL_S = 30.0
UNKNOWN_TTL_S = 300.0
# A server that answered nothing at all (not running yet, or unloading) is not one that
# reports no size, and is asked again soon.
UNREACHABLE_TTL_S = 10.0

TYPED_DETAIL = "Typed in Settings → LLM Providers."
NOT_LOADED_DETAIL = "The model isn't loaded, so the server can't say its context size yet."
UNKNOWN_DETAIL = "The server doesn't report a context size, so type the model's size."
UNREACHABLE_DETAIL = "The server didn't answer, so its context size isn't known yet."


@dataclass(frozen=True)
class ContextWindow:
    tokens: int | None
    source: Source
    detail: str


# (provider id, base URL, model) -> (expires at, on the monotonic clock; the answer)
_cache: dict[tuple[str, str, str], tuple[float, ContextWindow]] = {}


def forget(provider_id: str) -> None:
    """Drop a provider's cached answers: its address or typed size just changed."""
    for key in [k for k in _cache if k[0] == provider_id]:
        _cache.pop(key, None)


def _size(value) -> int | None:
    """A context size, or None: a positive int, and never a bool."""
    return value if isinstance(value, int) and not isinstance(value, bool) and value > 0 else None


async def detect(provider, model: str | None) -> ContextWindow:
    """How many tokens one request to `model` on `provider` may hold. `provider` is the
    row or anything with its `id`, `base_url`, `api_key` and `context_tokens`."""
    typed = _size(getattr(provider, "context_tokens", None))
    if typed is not None:
        return ContextWindow(typed, "typed", TYPED_DETAIL)
    key = (provider.id, provider.base_url, model or "")
    now = time.monotonic()
    cached = _cache.get(key)
    if cached is not None and cached[0] > now:
        return cached[1]
    answered: list[bool] = []
    try:
        found = await _ask_server(provider.base_url, getattr(provider, "api_key", "") or "", model, answered)
    except Exception:  # noqa: BLE001 — a meter must never break a send or a preview
        logger.debug("Context size probe failed", exc_info=True)
        found = None
    if found is None and not answered:
        found, ttl = ContextWindow(None, "unknown", UNREACHABLE_DETAIL), UNREACHABLE_TTL_S
    elif found is None:
        found, ttl = ContextWindow(None, "unknown", UNKNOWN_DETAIL), UNKNOWN_TTL_S
    else:
        ttl = FOUND_TTL_S
    _cache[key] = (now + ttl, found)
    return found


async def _ask_server(base_url: str, api_key: str, model: str | None,
                      answered: list[bool]) -> ContextWindow | None:
    """The server's answer, or None. Appends to `answered` for each HTTP response of any
    status, so the caller can tell "says nothing" from "did not answer"."""
    root = server_root(base_url)
    headers = _headers(api_key)

    async with httpx.AsyncClient(timeout=PROBE_TIMEOUT_S, transport=_transport()) as client:
        async def get(url: str):
            try:
                resp = await client.get(url, headers=headers)
            except Exception:  # noqa: BLE001 — unreachable: no answer here
                return None
            answered.append(True)
            try:
                return resp.json() if resp.status_code == 200 else None
            except Exception:  # noqa: BLE001 — not JSON: no answer here
                return None

        async def skip():
            return None

        lmstudio, models, slots, props = await asyncio.gather(
            get(f"{root}/api/v0/models") if model else skip(),
            get(f"{base_url.rstrip('/')}/models") if model else skip(),
            get(f"{root}/slots"),
            get(f"{root}/props"),
        )

    if model:
        found = _from_lmstudio(lmstudio, model)
        if found is not None:
            return found
        tokens = _from_models(models, model)
        if tokens is not None:
            return ContextWindow(tokens, "server", "Reported by the server for this model.")
    for tokens in (_from_slots(slots), _from_props(props)):
        if tokens is not None:
            return ContextWindow(tokens, "server", "Reported by the server.")
    return None


def _entry(body, model: str) -> dict | None:
    """The `data` entry whose `id` is `model`, from an OpenAI-shaped model list."""
    data = body.get("data") if isinstance(body, dict) else None
    if not isinstance(data, list):
        return None
    return next((e for e in data if isinstance(e, dict) and e.get("id") == model), None)


def _from_lmstudio(body, model: str) -> ContextWindow | None:
    entry = _entry(body, model)
    if entry is None or "state" not in entry:  # not LM Studio's shape
        return None
    if entry.get("state") != "loaded":
        return ContextWindow(None, "not_loaded", NOT_LOADED_DETAIL)
    tokens = _size(entry.get("loaded_context_length"))
    return ContextWindow(tokens, "server", "Reported by LM Studio for the loaded model.") if tokens else None


def _from_models(body, model: str) -> int | None:
    entry = _entry(body, model)
    if entry is None:
        return None
    meta = entry.get("meta")
    candidates = (meta.get("n_ctx") if isinstance(meta, dict) else None,
                  entry.get("max_model_len"), entry.get("context_length"))
    return next((t for t in map(_size, candidates) if t is not None), None)


def _from_slots(body) -> int | None:
    if not isinstance(body, list):
        return None
    return next((t for t in (_size(s.get("n_ctx")) for s in body if isinstance(s, dict)) if t), None)


def _from_props(body) -> int | None:
    settings = body.get("default_generation_settings") if isinstance(body, dict) else None
    return _size(settings.get("n_ctx")) if isinstance(settings, dict) else None
