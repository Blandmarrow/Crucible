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
  reserve for the next load, so Crucible only shrinks while `loaded` is True and resets to
  `null` before unloads, if Strata self-unloaded while shrunk, when PyTorch becomes idle
  with no GPU claims active, when `llm_gpu_handoff` is disabled, and on startup/shutdown
  (including unloaded elastic servers on startup).
- `POST /v1/unload?wait=1` with a JSON body (`{}`; bodiless POST is 415) drops the model
  in ~2 s; the next request reloads it automatically when `auto_load` is True. If
  `/v1/status` explicitly reports `auto_load: False`, Crucible skips unloading and leaves
  Strata loaded with a note. Crucible uses a 60 s client timeout (`_UNLOAD_TIMEOUT_S`) —
  shorter than Strata's 300 s wait — because this runs on the single job worker and any
  in-flight request during handoff is from another install sharing the server; timing out
  records a note and lets generation proceed.

**Manual captioning and ComfyUI.** Nothing frees ComfyUI's models for a caption job
started by hand outside an automated run; only an automated run's `handoff_to_local` stage
calls `ComfyClient.free()`.

## The unified service (`backend/services/llm_server.py`)

All local LLM unload and VRAM handoff code lives here (LM Studio `/api/v1/models/unload`
and Ollama `keep_alive: 0` moved out of `run_service.py` in M13 Phase 2). Remote providers
(`_is_remote`) are never touched. Every network helper is best effort and never raises.

| Function | Role |
|---|---|
| `strata_health` / `strata_status` / `set_strata_vram` / `unload_strata` | Probe Strata, shrink/restore elastic VRAM (`reserve_mib: null` on restore), or unload |
| `unload_lmstudio` / `unload_ollama` / `free_llm_model` | Shared LM Studio & Ollama unload (called by ComfyUI `free_rewrite_model` / `free_caption_model` / `_release_gpu` via `run_service._free_llm`, and by general handoff) |
| `free_local_llm_servers()` | Before ComfyUI generates (`run_service._handoff("to_comfy")`, `comfy_generate`'s `_run`): concurrently probes and unloads every loaded local Strata (unless `auto_load: False`), LM Studio, and Ollama server (deduplicated by canonical local root; unreachable ports short-circuit after one failed connect) |
| `prepare_gpu_for_pytorch(needed_mb, ...)` | Async pre-load hook called by `ModelManager._prepare_for_load`: no-op if handoff is off, if PyTorch runs on `cpu` (MPS proceeds because Apple Silicon unified memory is shared), or if non-exclusive and `device.mem_free_mb() > needed_mb + 1024`; exclusive loads skip the free-memory check and always unload; non-exclusive loads shrink elastic Strata (`used + needed + 1024`), verify `device.mem_free_mb()`, and fall back to `{"reserve_mib": null}` + `/v1/unload?wait=1` if non-elastic or insufficient (skipping unload when `auto_load: False`); also concurrently unloads local LM Studio / Ollama |
| `prepare_gpu_for_local_llm(base_url)` | Before local LLM chat, provider probes (`tool_probe`, `vision_probe`, `logprobs_probe`), captioning, caption check, Look For, attribute batch tagging (`attribute_tagger.py`), or prompt generation starts: when handoff is on and no exclusive GPU hold or active GPU claim is running, evicts idle PyTorch models via `model_manager.evict_all()` and restores Strata's startup reserve |
| `restore_strata_vram_if_idle()` + `restore_and_clear_server_states()` + `on_startup()` / `on_shutdown()` | Restores `{"reserve_mib": null}` once `model_manager` holds zero models and no GPU claims/holds remain, unconditionally when `llm_gpu_handoff` is turned off, in a background task at app startup (including unloaded elastic servers), and on graceful shutdown |

**Windows WDDM free-VRAM reporting:** `device.mem_free_mb()` takes `min(torch.cuda.mem_get_info(), nvidia-smi memory.free)` on NVIDIA CUDA (matched by GPU UUID) rather than trusting `torch.cuda.mem_get_info()` alone, because Windows WDDM includes evictable shared budget and can report ~27 GiB free while Strata holds ~30 GiB of dedicated VRAM. Because Strata's own CUDA free-VRAM counter can also read ~700 MiB above `nvidia-smi` dedicated free memory on Windows, `prepare_gpu_for_pytorch` performs one adaptive `/v1/vram` retry (`target_reserve + shortfall`) when the first shrink made progress or Strata still holds shrinkable expert cache before falling back to `{"reserve_mib": null}` + `/v1/unload?wait=1`.

**LM Studio in-flight unload drain (verified live 2026-12-27):** unlike Strata's `/v1/unload?wait=1`, LM Studio's `POST /api/v1/models/unload` does **not** wait for an active completion — calling it mid-stream unloads immediately (~0.5 s) and truncates the active SSE stream with no `[DONE]` and `finish_reason=None`. To protect Crucible's own replies, `unload_lmstudio` checks `GET /api/v1/models` first and, when models are loaded, wraps its unload POST in `llm_limiter.drain(base_url, timeout_s=60.0)` — pausing new Crucible acquisitions and waiting for in-flight Crucible requests on that local server to finish (skipping the unload with a note if still busy after 60 s). Requests from *external* apps outside Crucible remain invisible to `llm_limiter` and can still be cut off by LM Studio.

## GPU claims, exclusive holds & `409` guard

Two layers track active GPU occupancy under `_state_lock`:

- **General GPU claims (`acquire_gpu_claim` / `release_gpu_claim`):** held across
  `ModelManager._run_loader` (from before `_prepare_for_load` until registration, or until
  the GPU thread finishes on cancellation) and across `ModelManager.upscaler_gpu_scope`
  (alongside a per-model pin). While any claim is active, `prepare_gpu_for_local_llm` and
  `restore_strata_vram_if_idle` neither evict active work nor expand a shrunk Strata.
- **Exclusive holds (`exclusive_gpu_hold`, `acquire_exclusive_hold`) & `"unloading"` mode:**
  held for `comfy_generate` jobs, `ModelManager.lease` on `EXCLUSIVE_MODEL_IDS`
  (`joycaption_alpha`, `joycaption_beta`, `sam3`) or any load that forced Strata
  `UNLOADED`, and `upscaler_gpu_scope` when Strata is unloaded. `unload_strata` sets
  `mode="unloading"` before awaiting `/v1/unload?wait=1` (reverting on failure). While a
  local Strata server is `unloading`, or `unloaded` under an active hold,
  `active_exclusive_gpu_reason_if_enabled(base_url)` returns the active job/model label:
  `chat_runner.start()`, the provider probes (tools, vision, logprobs, and `probe-all`), and one-shot `POST /comfy/generate-prompts`
  fail fast with HTTP `409` (storing nothing), and `chat_runner._execute()` in
  `backend/services/chat_runner/execution.py` re-checks after
  acquiring each round's slot and ends the reply with `error_kind="gpu_busy"` if Strata
  unloaded between tool rounds. Remote providers are never blocked.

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

Live RTX 5090 verification (2026-12-26–27) also confirmed: Windows WDDM `nvidia-smi`
cross-check and adaptive `/v1/vram` shrink retry against Strata 0.2.28, real ComfyUI
0.41.0 runs with handoff off (Strata untouched) and on (Strata unloaded, canonical
`127.0.0.1`/`localhost` `409` chat and tool-probe refusal, `ComfyClient.free()` reclaiming
~9.3 GB, and clean Strata `auto_load` recovery), Analyst chat jumping ahead of a live
10-image caption job with `waiting_for_slot` SSE and clean `SlotSkipped` cancel, and the
LM Studio immediate in-flight unload behaviour noted above.
