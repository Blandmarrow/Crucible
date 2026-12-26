# Local LLM GPU handoff (Strata, LM Studio, Ollama)

**Status: living.** How Crucible shares a single GPU between local LLM servers (Strata,
LM Studio, Ollama), ComfyUI, and local PyTorch ML models (M6 §9, M13 Phase 2,
[decision 10](../decisions.md#10-unload-a-local-strata-server-while-comfyui-generates)).
ComfyUI run stages live in `docs/dev/comfyui/run-stages.md`; the provider rows live in
`docs/dev/llm-providers.md`; PyTorch model loading and eviction live in
`docs/dev/models/lifecycle.md` and `docs/dev/models/residency.md`.

## Why it exists

Local LLM servers such as Strata size their expert cache to the whole GPU they start on,
so on a single card they cannot coexist at full size with ComfyUI or large PyTorch models.
On a card with room for both, unloading only costs a reload, so the behaviour stays opt-in
(`ThresholdSettings.llm_gpu_handoff`, off by default, Decision 10).

## Verified Strata contract (0.2.28 / Terminal 0.1.75.2)

- `GET /health` answers `{"service": "strata", "loaded": <bool>, …}`.
- `GET /v1/status` adds `"vram": {"elastic": <bool>, …}` and `"auto_load": <bool>`.
- `POST /v1/vram` with `{"reserve_mib": <int | null>}` shrinks an elastic engine's expert
  cache so at least `reserve_mib` MiB stays free, or restores its startup reserve when
  `reserve_mib` is `null` (**never `0`**, which asks for 0 MiB headroom). Requires
  `--vram-elastic` (else HTTP 400). Calling `/v1/vram` while `loaded` is False persists the
  reserve for the next load, so Crucible only shrinks while `loaded` is True and always
  resets to `null` before/after unloads, when PyTorch becomes idle, and on startup/shutdown.
- `POST /v1/unload?wait=1` with a JSON body (`{}`; bodiless POST is 415) drops the model
  in ~2 s; the next request reloads it automatically (`auto_load`). Crucible uses a 60 s
  client timeout (`_UNLOAD_TIMEOUT_S`).

## The unified service (`backend/services/llm_server.py`)

All local LLM unload and VRAM handoff code lives here (LM Studio `/api/v1/models/unload`
and Ollama `keep_alive: 0` moved out of `run_service.py` in M13 Phase 2). Remote providers
(`_is_remote`) are never touched. Every network helper is best effort and never raises.

| Function | Role |
|---|---|
| `strata_health` / `strata_status` / `set_strata_vram` / `unload_strata` | Probe Strata, shrink/restore elastic VRAM (`reserve_mib: null` on restore), or unload |
| `unload_lmstudio` / `unload_ollama` / `free_llm_model` | Shared LM Studio & Ollama unload (called by ComfyUI `free_rewrite_model` / `free_caption_model` / `_release_gpu` via `run_service._free_llm`, and by general handoff) |
| `free_local_llm_servers()` | Before ComfyUI generates (`run_service._handoff("to_comfy")`, `comfy_generate`'s `_run`): unloads every loaded local Strata server (deduplicated by `server_root`) |
| `prepare_gpu_for_pytorch(needed_mb, ...)` | Async pre-load hook called by `ModelManager._prepare_for_load`: no-op if handoff is off or `device.mem_free_mb() > needed_mb + 1024`; shrinks elastic Strata (`used + needed + 1024`), verifies `device.mem_free_mb()`, and falls back to `{"reserve_mib": null}` + `/v1/unload?wait=1` if non-elastic, exclusive, or insufficient; also best-effort unloads local LM Studio / Ollama |
| `prepare_gpu_for_local_llm(base_url)` | Before local LLM chat, captioning, caption check, Look For, or prompt generation starts: when handoff is on and no exclusive GPU hold is active, evicts idle PyTorch models via `model_manager.evict_all()` and restores Strata's startup reserve |
| `restore_strata_vram_if_idle()` + `on_startup()` / `on_shutdown()` | Restores `{"reserve_mib": null}` once `model_manager` holds zero models and on app startup/shutdown (only when `llm_gpu_handoff` is on) |

## Exclusive GPU holds & `409` chat guard

`exclusive_gpu_hold(reason)` (for `comfy_generate` jobs) and `acquire_exclusive_hold` /
`release_exclusive_hold` (for `ModelManager.lease` on `EXCLUSIVE_MODEL_IDS` —
`joycaption_alpha`, `joycaption_beta`, `sam3` — or any load that forced Strata `UNLOADED`)
record active exclusive GPU claims. While a local Strata server is `UNLOADED` under an
active hold, `active_exclusive_gpu_reason(base_url)` returns the active job/model name,
and `chat_runner.start()` fails fast with HTTP `409` naming it (storing nothing). Remote
providers are never blocked.

## The setting

`ThresholdSettings.llm_gpu_handoff` (default `False`, migration `a3c7e9b1d5f2`). In
Settings, the checkbox lives under **Settings → LLM Providers → Local GPU Handoff** (with
a pointer button on **Settings → ComfyUI**). Turning it on in the UI also defaults
`clip_text_on_cpu` to on so quick CLIP text queries do not bump a local LLM (both toggles
remain independent and editable).

## Testing

`backend/tests/test_llm_gpu_handoff.py` drives `FakeStrata` and `ElasticFakeStrata` behind
`run_service._LLM_TRANSPORT` (which `llm_server._transport()` reads at call time so the
autouse `_no_real_llm_server` fixture covers it). Covers: setting off (zero requests,
including on startup), dedupe by `server_root`, elastic `/v1/vram` shrink + `null` restore,
non-elastic and insufficient-free-VRAM fallback to `/v1/unload?wait=1`, unified LM Studio
and Ollama unloads, idle PyTorch eviction before local LLM work, ComfyUI runs, and the
`409` exclusive-GPU chat guard (`test_chat_send.py`, `test_model_manager_handoff.py`).
