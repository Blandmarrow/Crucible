# Decision 26: Provider-aware GPU handoff and two-tier chat priority

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-26.
- **Status:** **Decided** (2026-12-27, by the user; M13 Phase 2 shipped in PR #313 and
  verified live on RTX 5090). Extends [decision 10](10-unload-strata-while-comfyui-generates.md).
- **Decision:**
  1. **Unified opt-in GPU handoff (`backend/services/llm_server.py`, `ThresholdSettings.llm_gpu_handoff` off by default):**
     move the toggle to **Settings → LLM Providers** (defaulting `clip_text_on_cpu` on when
     enabled) and coordinate local Strata, LM Studio, and Ollama servers across both ComfyUI
     and Crucible's local PyTorch ML models (scoring, captioning, detection, upscaling).
     ComfyUI always unloads loaded local LLM models; non-exclusive PyTorch loads ask elastic
     Strata to shrink (`POST /v1/vram` with `reserve_mib`) and verify free CUDA memory before
     falling back to `/v1/unload?wait=1`; exclusive models (`JoyCaption`, `SAM3`) skip the
     free-memory check and unload directly. Remote providers and CPU-only PyTorch installs are
     untouched; Apple Silicon (`mps`) participates because unified memory is shared. Strata
     servers reporting `auto_load: False` are left loaded with a note. Shrunk reserves always
     reset via `reserve_mib: null` (never `0`) once PyTorch is idle with no GPU claims, when
     Strata self-unloads while shrunk, when `llm_gpu_handoff` is turned off, in a background
     task at startup, and on shutdown.
  2. **GPU claims and exclusive `409`/`gpu_busy` guards:** hold general GPU-in-use claims
     from before `_prepare_for_load` until registration (or until the GPU thread exits on
     cancellation) and across `upscaler_gpu_scope` (with per-model pins) so concurrent local
     LLM requests neither evict active work nor expand a shrunk Strata. Block new chat sends,
     provider probes, and one-shot prompt generation with HTTP `409` while Strata is
     `unloading` or `unloaded` under an active exclusive hold, and stop a running multi-round
     chat reply with `error_kind="gpu_busy"` if Strata unloads between tool rounds.
  3. **Two-tier priority request limiter (`backend/services/llm_limiter.py`):** route every
     OpenAI-compatible request through `llm_limiter.slot(...)` with `INTERACTIVE` ahead of
     `BACKGROUND`, collapse local providers on the same host+port to one canonical local key
     (`min(max_concurrent)` across contending rows), and hold a 2 s `interactive_turn` grace
     window between chat tool rounds to protect local KV prompt caches.
- **Rationale:**
  - Single-GPU workstations run Analyst Chat, background captioning/checks/Look For, local
    PyTorch ML models, and ComfyUI on the same card. Decision 10 only unloaded Strata for
    ComfyUI, leaving PyTorch model loads, LM Studio, Ollama, and chat-vs-caption contention
    uncoordinated.
  - Elastic `/v1/vram` shrinking lets lightweight PyTorch models coexist with Strata without
    paying a ~40 s reload, while `reserve_mib: null` resets and exclusive `409` guards avoid
    OOM reload collisions and stranded low-VRAM caps.
  - Priority queuing with a short KV-cache grace window keeps Analyst Chat responsive even
    during long captioning or tagging runs without duplicating queue infrastructure.
- **Rejected alternatives:**
  - **Unloading Strata unconditionally for every PyTorch model:** wastes a ~40 s reload on
    elastic Strata even for small models like DINOv2, NSFW, or tag embedder.
  - **Waiting indefinitely mid-chat behind an exclusive GPU job:** a 20-minute ComfyUI or
    JoyCaption batch would leave a chat hanging; failing fast with `409` / `gpu_busy` keeps
    behaviour consistent and lets the user switch providers or retry when done.
  - **Separate per-provider limits for rows sharing one local server:** lets two provider
    rows pointed at the same `localhost` port exceed the server's slot count and thrash its
    KV cache.
- **How it's verified:** `backend/tests/test_llm_gpu_handoff.py`,
  `backend/tests/test_model_manager_handoff.py`, `backend/tests/test_llm_limiter.py`,
  `backend/tests/test_chat_send.py`, `frontend/e2e/settings.spec.ts`, and
  `frontend/e2e/chat.spec.ts`, plus live RTX 5090 checks against Strata 0.2.28, ComfyUI
  0.41.0, and LM Studio (2026-12-26–27; documented in `docs/dev/comfyui/gpu-handoff.md`).
