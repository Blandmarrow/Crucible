"""Provider-aware GPU handoff for local LLM servers (Strata, LM Studio, Ollama).

Coordinates VRAM between local LLM servers, ComfyUI, and Crucible's local PyTorch ML
models (scoring, captioning, detection, upscaling). Remote providers (`_is_remote`) are
never touched here.

**Strata contract** (verified against Strata 0.2.28 / Terminal 0.1.75.2):
- `GET /health` answers `{"service": "strata", "loaded": <bool>, …}`.
- `GET /v1/status` adds `"vram": {"elastic": <bool>, …}` and `"auto_load": <bool>`.
- `POST /v1/vram` with `{"reserve_mib": <int | null>}` shrinks an elastic engine's expert
  cache so at least `reserve_mib` MiB stays free, or restores its startup reserve when
  `reserve_mib` is `null` (never `0`, which asks for 0 MiB headroom). Requires
  `--vram-elastic` (else HTTP 400). Calling `/v1/vram` while unloaded persists the
  reserve for the next load, so Crucible only shrinks when `loaded` is True and resets to
  `null` before/after unloads and once PyTorch models are idle.
- `POST /v1/unload?wait=1` with `{}` drops the model in ~2 s; the next request auto-loads
  it when `auto_load` is True.

**Opt-in by default (Decision 10):** GPU handoff is gated by
`ThresholdSettings.llm_gpu_handoff` (off by default). When off, `free_local_llm_servers`,
`prepare_gpu_for_pytorch`, `prepare_gpu_for_local_llm`, the 409 exclusive-GPU guard, and
startup/shutdown hooks are no-ops and send zero requests.

**Exclusive GPU holds (`409` chat guard):** While ComfyUI generation or an exclusive
PyTorch model (`JoyCaption`, `SAM3`, or any leased/loading model whose handoff forced
Strata to `UNLOADED`) holds the GPU, `active_exclusive_gpu_reason(base_url)` returns the
active job/model label so `chat_runner.start()` (and probes / one-shot prompt gen) can
fail fast with HTTP 409 instead of letting Strata's `auto_load` collide with the active
GPU job.

Every network helper is best effort: it returns notes or booleans and never raises, so a
handoff failure never breaks the job that asked. All requests go through
`run_service._LLM_TRANSPORT`, read at call time, so the autouse `_no_real_llm_server`
test fixture covers this module too.
"""
from __future__ import annotations

import asyncio
import contextlib
import itertools
import logging
import threading
from collections.abc import AsyncIterator
from dataclasses import dataclass
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.ext.asyncio import AsyncSession

from backend.ml import device as _device

logger = logging.getLogger(__name__)

# /v1/unload?wait=1 lets a request in flight finish first (Strata waits up to 300 s).
# Ours gives up sooner: this runs on the single job worker, and a request in flight here
# can only be another install's, sharing the server. Then the unload is a note and the
# generation goes ahead (docs/dev/comfyui/gpu-handoff.md).
_UNLOAD_TIMEOUT_S = 60.0
_VRAM_TIMEOUT_S = 30.0
_HEALTH_TIMEOUT_S = 3.0
# Fast TCP connect timeout for local probes so stopped loopback servers (which incur
# ~2 s SYN retries per address family on Windows) fail quickly without stalling loads.
_CONNECT_TIMEOUT_S = 1.5
_LMSTUDIO_TIMEOUT_S = 10.0
_LMSTUDIO_DRAIN_TIMEOUT_S = _UNLOAD_TIMEOUT_S
_OLLAMA_TIMEOUT_S = 10.0

# Reserve headroom on top of PyTorch's resident + needed VRAM to cover CUDA context
# overhead (~640 MiB, PM-035) plus allocator fragmentation.
_VRAM_HEADROOM_MB = 1024
# Minimum acceptable free VRAM margin after an elastic shrink before falling back to unload.
_SHRINK_VERIFY_MARGIN_MB = 512


@dataclass
class _ServerState:
    mode: str = "full"  # "full" | "shrunk" | "unloading" | "unloaded"
    reserve_mib: int | None = None
    base_url: str = ""
    api_key: str = ""
    label: str = "Strata"
    unloading_reason: str = ""


# Guarded by `_state_lock` so sync lease acquire/release on ModelManager and async
# callers on the event loop share a consistent view.
_state_lock = threading.Lock()
_server_states: dict[str, _ServerState] = {}
_exclusive_holds: dict[int, str] = {}
# General GPU-in-use claims (held during PyTorch model loads and across upscale jobs,
# even when Strata only shrank): prevent `prepare_gpu_for_local_llm` and
# `restore_strata_vram_if_idle` from restoring Strata or evicting models mid-work.
_gpu_claims: dict[int, str] = {}
_hold_tokens = itertools.count(1)


def reset_state_for_tests() -> None:
    """Clear in-memory server states, GPU claims, and exclusive holds between tests."""
    with _state_lock:
        _server_states.clear()
        _exclusive_holds.clear()
        _gpu_claims.clear()


def clear_server_states() -> None:
    """Forget cached local server states (sync helper; prefer `restore_and_clear_server_states`)."""
    with _state_lock:
        _server_states.clear()


async def restore_and_clear_server_states() -> None:
    """Reset `reserve_mib: null` on every tracked shrunk Strata server, then clear states.

    Called when `llm_gpu_handoff` is turned off so a shrunk server never stays capped after
    Crucible stops managing it (even while a PyTorch model is still resident).
    """
    with _state_lock:
        shrunk = [
            _ServerState(
                mode=st.mode, reserve_mib=st.reserve_mib,
                base_url=st.base_url, api_key=st.api_key, label=st.label,
            )
            for st in _server_states.values()
            if st.mode == "shrunk" and st.base_url
        ]
    if shrunk:
        await asyncio.gather(
            *(set_strata_vram(st.base_url, st.api_key, reserve_mib=None) for st in shrunk),
            return_exceptions=True,
        )
    clear_server_states()


def _transport() -> httpx.AsyncBaseTransport | None:
    from backend.services import run_service

    return run_service._LLM_TRANSPORT


def server_root(base_url: str) -> str:
    """A provider's base URL without its trailing `/v1`: where `/health` lives."""
    root = base_url.rstrip("/")
    return root[: -len("/v1")] if root.endswith("/v1") else root


def canonical_local_root(base_url: str) -> str:
    """Normalized key for a local server root so `localhost`, `127.0.0.1`, and `[::1]`
    on the same port collapse to one identity for state tracking and concurrency limiting.
    HTTP requests still use the provider's original `base_url`."""
    root = server_root(base_url).lower()
    try:
        parts = urlsplit(root)
    except ValueError:
        return root
    host = (parts.hostname or "").lower()
    if host in ("localhost", "::1", "127.0.0.1"):
        port = f":{parts.port}" if parts.port is not None else ""
        path = parts.path.rstrip("/")
        return f"{parts.scheme}://127.0.0.1{port}{path}"
    return root


def _root_key(base_url: str) -> str:
    return canonical_local_root(base_url)


def _headers(api_key: str) -> dict[str, str]:
    return {"Authorization": f"Bearer {api_key}"} if api_key else {}


# ── GPU-in-use claims, exclusive GPU holds & 409 chat guard ───────────────────


def acquire_gpu_claim(reason: str) -> int:
    """Register active PyTorch GPU work (loading or running a job); returns a token.

    While any GPU claim is held, `restore_strata_vram_if_idle` and
    `prepare_gpu_for_local_llm` will not expand a shrunk Strata or evict PyTorch models.
    """
    with _state_lock:
        token = next(_hold_tokens)
        _gpu_claims[token] = reason
        return token


def release_gpu_claim(token: int | None) -> None:
    """Release a previously acquired GPU-in-use claim token."""
    if token is None:
        return
    with _state_lock:
        _gpu_claims.pop(token, None)


def has_gpu_claim() -> bool:
    with _state_lock:
        return bool(_gpu_claims)


def acquire_exclusive_hold(reason: str) -> int:
    """Register an active exclusive GPU job/model; returns a release token."""
    with _state_lock:
        token = next(_hold_tokens)
        _exclusive_holds[token] = reason
        return token


def release_exclusive_hold(token: int | None) -> None:
    """Release a previously acquired exclusive GPU hold token."""
    if token is None:
        return
    with _state_lock:
        _exclusive_holds.pop(token, None)


def has_exclusive_hold() -> bool:
    with _state_lock:
        return bool(_exclusive_holds)


def get_runtime_snapshot() -> dict:
    """In-memory snapshot of tracked local LLM server states and active GPU holds/claims.

    Pure O(1) lock read with zero network or DB I/O. Used by `/providers/runtime-status`
    for TopBar urgent contention pills and Settings → LLM Providers live status.
    """
    with _state_lock:
        servers = [
            {
                "root_key": key,
                "label": st.label,
                "base_url": st.base_url,
                "mode": st.mode,
                "reserve_mib": st.reserve_mib,
                "unloading_reason": st.unloading_reason,
            }
            for key, st in _server_states.items()
        ]
        return {
            "servers": servers,
            "exclusive_holds": list(_exclusive_holds.values()),
            "gpu_claims": list(_gpu_claims.values()),
        }


@contextlib.asynccontextmanager
async def exclusive_gpu_hold(reason: str) -> AsyncIterator[None]:
    """Hold an exclusive GPU claim for the duration of an async job (e.g. ComfyUI)."""
    token = acquire_exclusive_hold(reason)
    try:
        yield
    finally:
        release_exclusive_hold(token)


def active_exclusive_gpu_reason(base_url: str) -> str | None:
    """If `base_url` names a local Strata server currently `UNLOADING` or `UNLOADED`
    for an active exclusive GPU job/model, return that job/model's human-readable reason;
    else None.

    Remote providers and servers that were not unloaded are never blocked.
    """
    if not base_url:
        return None
    from backend.schemas.openai_provider import _is_remote

    if _is_remote(base_url):
        return None
    key = _root_key(base_url)
    with _state_lock:
        state = _server_states.get(key)
        if state is None:
            return None
        if state.mode == "unloading":
            if _exclusive_holds:
                return next(iter(_exclusive_holds.values()))
            return state.unloading_reason or "another GPU job"
        if state.mode != "unloaded" or not _exclusive_holds:
            return None
        # Return the first active exclusive hold label.
        return next(iter(_exclusive_holds.values()))


async def active_exclusive_gpu_reason_if_enabled(
    base_url: str, db: AsyncSession | None = None
) -> str | None:
    """Same as `active_exclusive_gpu_reason`, gated on `llm_gpu_handoff` being enabled
    so disabling handoff never leaves a stale 409 active."""
    reason = active_exclusive_gpu_reason(base_url)
    if reason is None:
        return None
    if not await handoff_enabled(db):
        await restore_and_clear_server_states()
        return None
    return reason


def server_was_unloaded(base_url: str | None = None) -> bool:
    """True if `base_url` (or any tracked local Strata server) is currently `UNLOADED`."""
    with _state_lock:
        if base_url is not None:
            st = _server_states.get(_root_key(base_url))
            return st is not None and st.mode == "unloaded"
        return any(st.mode == "unloaded" for st in _server_states.values())


def _set_server_state(
    base_url: str,
    mode: str,
    *,
    reserve_mib: int | None = None,
    api_key: str = "",
    label: str = "Strata",
    unloading_reason: str = "",
) -> None:
    key = _root_key(base_url)
    with _state_lock:
        prev = _server_states.get(key)
        _server_states[key] = _ServerState(
            mode=mode,
            reserve_mib=reserve_mib,
            base_url=base_url or (prev.base_url if prev else ""),
            api_key=api_key or (prev.api_key if prev else ""),
            label=label or (prev.label if prev else "Strata"),
            unloading_reason=unloading_reason if mode == "unloading" else "",
        )


def _get_server_state(base_url: str) -> _ServerState | None:
    with _state_lock:
        st = _server_states.get(_root_key(base_url))
        if st is None:
            return None
        return _ServerState(
            mode=st.mode, reserve_mib=st.reserve_mib,
            base_url=st.base_url, api_key=st.api_key, label=st.label,
            unloading_reason=st.unloading_reason,
        )


# ── Strata probes & control ────────────────────────────────────────────────────


def _probe_timeout() -> httpx.Timeout:
    return httpx.Timeout(_HEALTH_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S)


async def _probe_strata(base_url: str, api_key: str = "") -> tuple[dict | None, bool]:
    """Probe a local server for Strata's `/v1/status` (falling back to `/health`).

    Returns `(body_or_None, reachable)`:
    - `(dict, True)`: reachable Strata server.
    - `(None, True)`: reachable non-Strata HTTP server (e.g. LM Studio or llama.cpp).
    - `(None, False)`: unreachable (connection refused / connect timeout), so callers
      must skip follow-up probes against the same dead port.
    """
    root = server_root(base_url)
    hdrs = _headers(api_key)
    async with httpx.AsyncClient(timeout=_probe_timeout(), transport=_transport()) as client:
        try:
            resp = await client.get(f"{root}/v1/status", headers=hdrs)
            if resp.status_code == 200:
                body = resp.json()
                if isinstance(body, dict) and body.get("service") == "strata":
                    return body, True
        except (httpx.ConnectError, httpx.TimeoutException):
            return None, False
        except Exception:
            pass
        try:
            resp = await client.get(f"{root}/health", headers=hdrs)
            if resp.status_code == 200:
                body = resp.json()
                if isinstance(body, dict) and body.get("service") == "strata":
                    return body, True
            return None, True
        except (httpx.ConnectError, httpx.TimeoutException):
            return None, False
        except Exception:
            return None, True


async def strata_health(base_url: str, api_key: str = "") -> dict | None:
    """The server's `/health` body if it is Strata, else None (including unreachable)."""
    try:
        async with httpx.AsyncClient(timeout=_probe_timeout(), transport=_transport()) as client:
            resp = await client.get(f"{server_root(base_url)}/health", headers=_headers(api_key))
        if resp.status_code != 200:
            return None
        body = resp.json()
    except Exception:
        return None
    return body if isinstance(body, dict) and body.get("service") == "strata" else None


async def strata_status(base_url: str, api_key: str = "") -> dict | None:
    """Strata's `/v1/status` (includes `vram.elastic` and `auto_load`), falling back to
    `/health` for older Strata servers or test fakes that only serve `/health`.
    Returns None if the server is not Strata or unreachable."""
    body, _reachable = await _probe_strata(base_url, api_key)
    return body


def _strata_is_elastic(status_body: dict) -> bool:
    vram = status_body.get("vram")
    return isinstance(vram, dict) and bool(vram.get("elastic"))


def _strata_can_auto_load(status_body: dict) -> bool:
    """True unless Strata explicitly reports `auto_load: False` (older servers / `/health`
    responses omit the field and are treated as auto-load capable)."""
    return bool(status_body.get("auto_load", True))


async def set_strata_vram(
    base_url: str, api_key: str = "", reserve_mib: int | None = None
) -> tuple[bool, dict | None]:
    """Call Strata's `POST /v1/vram` with `{"reserve_mib": reserve_mib}`.

    `reserve_mib=None` sends JSON `null`, restoring the engine's startup reserve.
    Best effort: returns `(ok, body_or_None)` and never raises.
    """
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_VRAM_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S),
            transport=_transport(),
        ) as client:
            resp = await client.post(
                f"{server_root(base_url)}/v1/vram",
                json={"reserve_mib": reserve_mib},
                headers=_headers(api_key),
            )
            resp.raise_for_status()
            body = resp.json()
        return True, body if isinstance(body, dict) else None
    except Exception as e:
        logger.info("Strata /v1/vram (reserve_mib=%r) at %s failed: %s", reserve_mib, base_url, e)
        return False, None


async def unload_strata(
    base_url: str, api_key: str = "", label: str = "Strata", *, reason: str = ""
) -> str:
    """Drop Strata's model from the GPU; the server keeps running. Returns a note."""
    prev = _get_server_state(base_url)
    reset_ok = False
    # If we previously shrank this server, reset its persisted reserve to startup default
    # (`null`) before unloading so the next auto_load does not inherit the temporary cap.
    if prev is not None and prev.mode == "shrunk":
        reset_ok, _ = await set_strata_vram(base_url, api_key, reserve_mib=None)
    # Mark `"unloading"` before awaiting `/v1/unload?wait=1` so concurrent chat requests
    # are blocked with 409 instead of racing the unload and immediately re-triggering auto_load.
    _set_server_state(
        base_url,
        "unloading",
        reserve_mib=None if (prev is None or prev.mode != "shrunk" or reset_ok) else prev.reserve_mib,
        api_key=api_key,
        label=label,
        unloading_reason=reason or "another GPU job",
    )
    try:
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_UNLOAD_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S),
            transport=_transport(),
        ) as client:
            # JSON body required: Strata answers 415 to a bodiless POST.
            resp = await client.post(
                f"{server_root(base_url)}/v1/unload",
                params={"wait": "1"},
                json={},
                headers=_headers(api_key),
            )
            resp.raise_for_status()
        _set_server_state(base_url, "unloaded", reserve_mib=None, api_key=api_key, label=label)
        return f"Unloaded {label}'s model from the GPU"
    except Exception as e:
        if prev is not None and prev.mode == "shrunk" and not reset_ok:
            _set_server_state(
                base_url, "shrunk", reserve_mib=prev.reserve_mib, api_key=api_key, label=label,
            )
        elif prev is not None and prev.mode == "unloaded":
            _set_server_state(base_url, "unloaded", reserve_mib=None, api_key=api_key, label=label)
        else:
            _set_server_state(base_url, "full", reserve_mib=None, api_key=api_key, label=label)
        logger.warning("Strata unload at %s failed: %s", base_url, e)
        return f"{label} did not unload its model ({type(e).__name__}); continuing"


# ── LM Studio & Ollama unload helpers (consolidated from run_service.py) ──────


async def unload_lmstudio(base_url: str, api_key: str, name: str | None = None) -> str:
    """Unload loaded instance(s) through LM Studio's native REST API (0.4+).

    When `name` is given (e.g. a ComfyUI run's `free_caption_model` / `free_rewrite_model`),
    unloads every loaded instance matching `name`. When `name` is None, unloads every loaded
    instance on the server (general GPU handoff).
    """
    root = server_root(base_url)
    hdrs = _headers(api_key)
    try:
        async with httpx.AsyncClient(timeout=_LMSTUDIO_TIMEOUT_S, transport=_transport()) as client:
            resp = await client.get(f"{root}/api/v1/models", headers=hdrs)
            if resp.status_code == 404:
                return "This provider has no unload API (LM Studio 0.4 or later has one); the model stays loaded"
            resp.raise_for_status()
            # An instance's id is the model's key, or the key plus ":N" for a second copy.
            ids = []
            for m in resp.json().get("models", []):
                for inst in (m.get("loaded_instances") or []):
                    inst_id = inst.get("id")
                    if not inst_id:
                        continue
                    if name is None or (
                        m.get("key") == name or inst_id == name or inst_id.startswith(f"{name}:")
                    ):
                        ids.append(inst_id)
            if not ids:
                return f"{name} was not loaded in LM Studio" if name else ""
            # LM Studio's /api/v1/models/unload cuts off active streams immediately (unlike
            # Strata's /v1/unload?wait=1). Drain Crucible's own in-flight slots on this
            # local server first and hold new acquisitions across the unload POST.
            from backend.services import llm_limiter

            async with llm_limiter.drain(base_url, timeout_s=_LMSTUDIO_DRAIN_TIMEOUT_S) as drained:
                if not drained:
                    label = name or "LM Studio"
                    logger.info(
                        "Skipping %s unload at %s: a Crucible request is still in flight after %.0fs",
                        label, base_url, _LMSTUDIO_DRAIN_TIMEOUT_S,
                    )
                    return f"Left {label} loaded (a request is still in flight); continuing"
                for instance_id in ids:
                    (await client.post(
                        f"{root}/api/v1/models/unload", json={"instance_id": instance_id}, headers=hdrs
                    )).raise_for_status()
        if name:
            return f"Unloaded {name} from LM Studio"
        return f"Unloaded {len(ids)} model{'s' if len(ids) != 1 else ''} from LM Studio"
    except Exception as e:
        logger.warning("LM Studio unload at %s failed: %s", base_url, e)
        label = name or "LM Studio"
        return f"Could not unload {label} ({type(e).__name__}); continuing"


async def unload_ollama(name: str | None = None, base_url: str | None = None) -> str:
    """Unload model(s) from Ollama via `keep_alive: 0`.

    When `name` is given (an explicit ComfyUI run stage freeing the `ollama:` model it
    just ran), unloads that model regardless of host address (e.g. `host.docker.internal`).
    When `name` is None (general GPU handoff), only touches a local Ollama server, queries
    `GET /api/ps`, and unloads every currently resident model (returns `""` if none loaded
    or unreachable).
    """
    from backend.config import settings
    from backend.schemas.openai_provider import _is_remote

    root = (base_url or settings.ollama_base_url).rstrip("/")
    if not root:
        return ""
    if name is not None:
        try:
            async with httpx.AsyncClient(timeout=_OLLAMA_TIMEOUT_S, transport=_transport()) as client:
                resp = await client.post(f"{root}/api/generate", json={"model": name, "keep_alive": 0})
                resp.raise_for_status()
            return f"Unloaded {name} from Ollama"
        except Exception as e:
            logger.warning("Ollama unload during a run failed: %s", e)
            return f"Ollama did not unload {name} ({type(e).__name__}); continuing"

    if _is_remote(root):
        return ""
    try:
        async with httpx.AsyncClient(timeout=_probe_timeout(), transport=_transport()) as client:
            resp = await client.get(f"{root}/api/ps")
            if resp.status_code != 200:
                return ""
            models = [m.get("name") for m in (resp.json().get("models") or []) if m.get("name")]
        if not models:
            return ""
        unloaded = []
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(_OLLAMA_TIMEOUT_S, connect=_CONNECT_TIMEOUT_S),
            transport=_transport(),
        ) as client:
            for model_name in models:
                r = await client.post(f"{root}/api/generate", json={"model": model_name, "keep_alive": 0})
                if r.status_code < 400:
                    unloaded.append(model_name)
        if unloaded:
            return f"Unloaded {len(unloaded)} model{'s' if len(unloaded) != 1 else ''} from Ollama"
    except Exception:
        pass
    return ""


async def free_llm_model(model: str) -> str:
    """After a ComfyUI run's caption or rewrite stage: unload the model it used.

    Best effort — any failure is a note, never a failed run.
    - `openai_compat:<provider_id>:<model>`: local Strata (when `llm_gpu_handoff` is on)
      via `/v1/unload`, else LM Studio's native API. Remote providers are left alone.
    - `ollama:<model>`: `keep_alive: 0`.
    - Local PyTorch captioner (Florence-2, JoyCaption, PaliGemma, WD14): `evict_all`.
    """
    if model.startswith("openai_compat:"):
        parts = model.split(":", 2)
        provider_id = parts[1] if len(parts) > 1 else ""
        name = parts[2] if len(parts) > 2 else ""
        from backend.database import AsyncSessionLocal
        from backend.models.openai_provider import OpenAIProvider
        from backend.schemas.openai_provider import _is_remote

        async with AsyncSessionLocal() as db:
            provider = await db.get(OpenAIProvider, provider_id)
        if provider is None:
            return "The provider was deleted; nothing to unload"
        if _is_remote(provider.base_url):
            return f"{provider.name} is a remote provider; its models are not on this GPU"

        # Check the setting first: when off, this stage sends exactly what it did before §9.
        if (
            await handoff_enabled()
            and await strata_health(provider.base_url, provider.api_key) is not None
        ):
            return await unload_strata(provider.base_url, provider.api_key, label=provider.name)
        return await unload_lmstudio(provider.base_url, provider.api_key, name or provider.default_model)
    if model.startswith("ollama:"):
        return await unload_ollama(model.removeprefix("ollama:"))

    from backend.ml.model_manager import model_manager

    resident = [m["id"] for m in model_manager.list_models() if m.get("loaded")]
    try:
        await model_manager.evict_all()
    except Exception as e:
        logger.info("evict_all after a run's LLM stage: %s", e)
    freed = [m for m in resident if m not in model_manager.leased_ids()]
    return f"Unloaded {len(freed)} local model{'s' if len(freed) != 1 else ''}"


# ── Setting & provider discovery ───────────────────────────────────────────────


async def handoff_enabled(db: AsyncSession | None = None) -> bool:
    """Whether Settings' GPU handoff (`llm_gpu_handoff`) is on. A failed read counts as off."""
    from backend.services.threshold_service import get_thresholds

    try:
        if db is not None:
            return bool((await get_thresholds(db)).llm_gpu_handoff)
        from backend.database import AsyncSessionLocal

        async with AsyncSessionLocal() as session:
            return bool((await get_thresholds(session)).llm_gpu_handoff)
    except Exception:
        logger.warning("Could not read the GPU handoff setting; treating it as off", exc_info=True)
        return False


async def _local_provider_servers() -> tuple[bool, dict[str, tuple[str, str, str]]]:
    """Return `(enabled, {root_key: (name, base_url, api_key)})` in one DB session."""
    from backend.database import AsyncSessionLocal
    from backend.models.openai_provider import OpenAIProvider
    from backend.schemas.openai_provider import _is_remote

    try:
        async with AsyncSessionLocal() as db:
            if not await handoff_enabled(db):
                return False, {}
            providers = (await db.execute(select(OpenAIProvider))).scalars().all()
            servers: dict[str, tuple[str, str, str]] = {}
            for p in providers:
                if not _is_remote(p.base_url):
                    servers.setdefault(_root_key(p.base_url), (p.name, p.base_url, p.api_key))
            return True, servers
    except Exception:
        logger.warning("Could not read the LLM providers for the GPU handoff", exc_info=True)
        return False, {}


# ── Coordinated handoff entry points ──────────────────────────────────────────


def _probe_pytorch_vram() -> tuple[str | None, int | None]:
    """Run on the GPU thread: return `(device_name_or_None, free_vram_mb_or_None)`."""
    free_mb = _device.mem_free_mb()
    try:
        dev = _device.get_device()
    except Exception:
        dev = None
    return dev, free_mb


async def _reset_shrunk_if_self_unloaded(base_url: str, api_key: str) -> None:
    """If Strata unloaded itself while Crucible had shrunk it, send `reserve_mib: null`
    so the persisted reserve does not cap the next auto_load."""
    prev = _get_server_state(base_url)
    if prev is not None and prev.mode == "shrunk":
        await set_strata_vram(base_url, api_key, reserve_mib=None)


async def free_local_llm_servers() -> list[str]:
    """Before ComfyUI generates: unload every loaded local LLM server (Strata, LM Studio,
    Ollama).

    No-op (empty list) while `llm_gpu_handoff` is off. Providers are deduplicated by
    canonical local server root (`localhost` == `127.0.0.1`) and probed concurrently.
    If a local Strata server is already unloaded, any prior shrunk reserve is cleared and
    its state is recorded as `"unloaded"` so the exclusive-GPU 409 guard protects ComfyUI
    against `auto_load`.
    """
    enabled, servers = await _local_provider_servers()
    if not enabled:
        return []

    async def _free_one(name: str, base_url: str, api_key: str) -> str | None:
        status, reachable = await _probe_strata(base_url, api_key)
        if not reachable:
            return None
        if status is not None:
            if not status.get("loaded"):
                await _reset_shrunk_if_self_unloaded(base_url, api_key)
                _set_server_state(base_url, "unloaded", reserve_mib=None, api_key=api_key, label=name)
                return None
            if not _strata_can_auto_load(status):
                return f"Left {name} loaded (auto_load is disabled)"
            return await unload_strata(base_url, api_key, label=name, reason="ComfyUI")
        note = await unload_lmstudio(base_url, api_key, name=None)
        if note and "no unload API" not in note and "Could not unload" not in note:
            return note
        return None

    server_tasks = [_free_one(name, base_url, api_key) for name, base_url, api_key in servers.values()]
    results = await asyncio.gather(*server_tasks, unload_ollama(name=None))
    return [note for note in results if note]


async def prepare_gpu_for_pytorch(
    needed_mb: int,
    *,
    used_pytorch_mb: int = 0,
    exclusive: bool = False,
    reason: str = "",
) -> tuple[list[str], bool]:
    """Free enough VRAM from local LLM servers before loading a PyTorch model.

    Runs on the event loop *after* HF weight downloads and *before* GPU allocation.
    Queries `device.get_device` + `device.mem_free_mb` via `device.run_on_gpu` so cold
    `import torch` / CUDA calls never run on the event loop (PM-035). Returns early on
    CPU-only PyTorch (leaving local LLMs untouched); proceeds on Apple Silicon (`mps`)
    because unified memory is shared. Returns `(notes, forced_unload)`: `forced_unload`
    is True when any local Strata server is `UNLOADED` for this load (including one
    already unloaded when `exclusive=True`).
    """
    enabled, servers = await _local_provider_servers()
    if not enabled:
        return [], False

    dev, free_mb = await _device.run_on_gpu(_probe_pytorch_vram)
    if dev == "cpu" and free_mb is None:
        return [], False
    if not exclusive and free_mb is not None and free_mb > needed_mb + _VRAM_HEADROOM_MB:
        return [], False

    target_reserve = max(0, int(used_pytorch_mb) + int(needed_mb) + _VRAM_HEADROOM_MB)

    async def _prepare_one(name: str, base_url: str, api_key: str) -> tuple[str | None, bool]:
        status, reachable = await _probe_strata(base_url, api_key)
        if not reachable:
            return None, False
        if status is not None:
            if not status.get("loaded"):
                await _reset_shrunk_if_self_unloaded(base_url, api_key)
                # Still record as unloaded so an exclusive job's 409 guard blocks auto_load.
                _set_server_state(base_url, "unloaded", reserve_mib=None, api_key=api_key, label=name)
                return None, exclusive
            if not exclusive and _strata_is_elastic(status):
                min_free_needed = needed_mb + _SHRINK_VERIFY_MARGIN_MB
                desired_free = needed_mb + _VRAM_HEADROOM_MB
                applied_reserve = target_reserve
                ok, body = await set_strata_vram(base_url, api_key, reserve_mib=applied_reserve)
                if ok:
                    free_after = await _device.run_on_gpu(_device.mem_free_mb)
                    # On Windows WDDM, Strata's internal CUDA free counter can sit ~700 MiB
                    # above nvidia-smi dedicated free VRAM, causing the first shrink to
                    # undershoot `min_free_needed` even while Strata still has shrinkable
                    # expert cache. Compensate with one adaptive retry before unloading.
                    if free_after is not None and free_after < min_free_needed:
                        reported_free = body.get("vram_free_mib") if isinstance(body, dict) else None
                        expert_slots = body.get("expert_slots") if isinstance(body, dict) else None
                        has_more_cache = expert_slots is None or (
                            isinstance(expert_slots, int) and expert_slots > 0
                        )
                        made_progress = free_mb is not None and free_after > free_mb
                        has_wddm_gap = (
                            isinstance(reported_free, (int, float))
                            and reported_free > free_after
                            and isinstance(expert_slots, int)
                            and expert_slots > 0
                        )
                        if has_more_cache and (made_progress or has_wddm_gap):
                            shortfall = max(1, desired_free - free_after)
                            retry_reserve = applied_reserve + shortfall
                            if isinstance(reported_free, (int, float)):
                                retry_reserve = max(retry_reserve, int(reported_free) + shortfall)
                            ok2, _body2 = await set_strata_vram(
                                base_url, api_key, reserve_mib=retry_reserve,
                            )
                            if ok2:
                                applied_reserve = retry_reserve
                                free_after = await _device.run_on_gpu(_device.mem_free_mb)
                    if free_after is None or free_after >= min_free_needed:
                        _set_server_state(
                            base_url, "shrunk", reserve_mib=applied_reserve,
                            api_key=api_key, label=name,
                        )
                        return f"Shrank {name}'s VRAM cache (reserve {applied_reserve} MiB)", False
                    logger.info(
                        "Strata shrink at %s left only %d MiB free (needed %d + %d); falling back to unload",
                        base_url, free_after, needed_mb, _SHRINK_VERIFY_MARGIN_MB,
                    )
                    # Clear the reserve we just set before unloading so next auto_load is clean.
                    await set_strata_vram(base_url, api_key, reserve_mib=None)
            if not _strata_can_auto_load(status):
                return f"Left {name} loaded (auto_load is disabled)", False
            note = await unload_strata(base_url, api_key, label=name, reason=reason)
            return note, server_was_unloaded(base_url)
        # Non-Strata local server: try LM Studio's native unload API (404 on llama.cpp etc. is ignored).
        note = await unload_lmstudio(base_url, api_key, name=None)
        if note and "no unload API" not in note and "Could not unload" not in note:
            return note, False
        return None, False

    server_tasks = [_prepare_one(name, base_url, api_key) for name, base_url, api_key in servers.values()]
    gathered = await asyncio.gather(*server_tasks, unload_ollama(name=None))
    server_results = gathered[:-1]
    ollama_note = gathered[-1]

    notes: list[str] = []
    forced_unload = False
    for note, unloaded in server_results:
        if note:
            notes.append(note)
        if unloaded:
            forced_unload = True
    if ollama_note:
        notes.append(ollama_note)

    return notes, forced_unload


async def restore_strata_vram_if_idle(*, force_probe: bool = False) -> None:
    """Restore `reserve_mib: null` on any shrunk Strata server once PyTorch holds nothing.

    No-op while any PyTorch model is still resident/leased, a GPU claim is active, or an
    exclusive hold is active. When `force_probe=True` (startup), only acts if
    `llm_gpu_handoff` is enabled and probes local Strata servers concurrently (including
    unloaded ones) to clear any stranded reserve from a prior crash.
    """
    if has_exclusive_hold() or has_gpu_claim():
        return
    from backend.ml.model_manager import model_manager

    if model_manager.has_resident_models():
        return

    with _state_lock:
        shrunk = [
            _ServerState(
                mode=st.mode, reserve_mib=st.reserve_mib,
                base_url=st.base_url, api_key=st.api_key, label=st.label,
            )
            for st in _server_states.values()
            if st.mode == "shrunk" and st.base_url
        ]

    async def _restore_tracked(st: _ServerState) -> None:
        ok, _body = await set_strata_vram(st.base_url, st.api_key, reserve_mib=None)
        if ok:
            _set_server_state(st.base_url, "full", reserve_mib=None, api_key=st.api_key, label=st.label)

    if shrunk:
        await asyncio.gather(*(_restore_tracked(st) for st in shrunk), return_exceptions=True)

    if force_probe:
        enabled, servers = await _local_provider_servers()
        if not enabled:
            return
        seen = {_root_key(st.base_url) for st in shrunk}

        async def _probe_and_reset(name: str, base_url: str, api_key: str) -> None:
            status, reachable = await _probe_strata(base_url, api_key)
            if not reachable or status is None or not _strata_is_elastic(status):
                return
            ok, _body = await set_strata_vram(base_url, api_key, reserve_mib=None)
            if ok:
                mode = "full" if status.get("loaded") else "unloaded"
                _set_server_state(base_url, mode, reserve_mib=None, api_key=api_key, label=name)

        probe_tasks = [
            _probe_and_reset(name, base_url, api_key)
            for key, (name, base_url, api_key) in servers.items()
            if key not in seen
        ]
        if probe_tasks:
            await asyncio.gather(*probe_tasks, return_exceptions=True)


async def prepare_gpu_for_local_llm(base_url: str) -> None:
    """Before a local LLM chat/caption/scan starts: evict idle PyTorch models and restore
    Strata's startup reserve so the LLM does not reload onto a crowded card.

    No-op when `llm_gpu_handoff` is off, when `base_url` is remote, or when an exclusive
    GPU job or active PyTorch GPU claim is running.
    """
    if not base_url:
        return
    from backend.schemas.openai_provider import _is_remote

    if _is_remote(base_url):
        return
    if not await handoff_enabled():
        return
    if has_exclusive_hold() or has_gpu_claim():
        return

    from backend.ml.model_manager import model_manager

    if model_manager.has_resident_models():
        try:
            await model_manager.evict_all()
        except Exception:
            logger.info("prepare_gpu_for_local_llm: evict_all failed", exc_info=True)
    await restore_strata_vram_if_idle()
    # If this server was previously unloaded and no GPU hold/claim remains, mark it full
    # again as the upcoming request will auto-load it.
    st = _get_server_state(base_url)
    if st is not None and st.mode == "unloaded" and not has_exclusive_hold() and not has_gpu_claim():
        _set_server_state(base_url, "full", reserve_mib=None, api_key=st.api_key, label=st.label)


async def on_startup() -> None:
    """Clear any stranded Strata VRAM reserve left by an earlier crash. Never raises."""
    try:
        await restore_strata_vram_if_idle(force_probe=True)
    except Exception:
        logger.debug("Startup Strata VRAM reset skipped", exc_info=True)


async def on_shutdown() -> None:
    """Restore Strata's startup VRAM reserve on graceful shutdown. Never raises."""
    try:
        with _state_lock:
            shrunk = [
                (st.base_url, st.api_key, st.label)
                for st in _server_states.values()
                if st.mode == "shrunk" and st.base_url
            ]

        async def _reset_one(base_url: str, api_key: str, label: str) -> None:
            await set_strata_vram(base_url, api_key, reserve_mib=None)
            _set_server_state(base_url, "full", reserve_mib=None, api_key=api_key, label=label)

        if shrunk:
            await asyncio.gather(
                *(_reset_one(base_url, api_key, label) for base_url, api_key, label in shrunk),
                return_exceptions=True,
            )
    except Exception:
        logger.debug("Shutdown Strata VRAM reset skipped", exc_info=True)
