# Analyst Next Plan — Autonomous Curation, Dataset Attributes & LoRA Iteration

**Status: transient (Exploring — direction agreed 2026-12-26; details not final).**
Its place in the active order is **M13** and **M14** in [roadmap.md](../roadmap.md#now).
When a phase lands, move its durable design into the relevant topic files under
`docs/dev/analyst/` (and `docs/dev/models/` or new subsystem docs as needed) and record
final rulings in [decisions.md](../decisions.md); delete this folder once all phases ship
or are dropped.

## North star

Let the user hand the Analyst a high-level curation goal over a large dataset
(1,000–10,000+ images, such as extracted video frames, 3D renders, or fanart) and have the
Analyst **scope a plan, get one approval, and execute start-to-finish** until the goal is
met.

Representative target workflow:

> *"Build a balanced art-style LoRA dataset from 10,000 video frames: minimum 10% scenery,
> 60% characters, 30% props, with every category balanced across camera angles and camera
> distances."*

Over multiple dataset versions, the same workflow should connect to external LoRA training
runs (AI-Toolkit and other trainers) so the Analyst can compare what went into `v1`
against the resulting checkpoint samples and help build `v2`.

## Core principles

1. **Provider-agnostic, local-first.** Every feature must work across all of Crucible's
   LLM providers — Strata, LM Studio, llama.cpp, Ollama, and billed remote APIs (Gemini,
   OpenAI, OpenRouter, etc.). Strata-specific controls (`/v1/vram`, `/v1/unload`,
   `2048×2048` / `4096` vision tokens) are optional accelerations, never hard
   requirements.
2. **Separate perception from global selection.** Deterministic Python owns counting,
   multi-axis quota balancing, deduplication, batching, retries, and VRAM handoffs. Vision
   LLMs own planning, narrow structured visual classification, and final visual audit.
3. **Phase-separated GPU execution.** Avoid VRAM ping-pong on single-GPU setups: run
   PyTorch scoring/embedding passes in one phase, release VRAM, and keep the local LLM
   resident for visual tagging and synthesis.
4. **Artifacts over prose.** Background steps write durable records (Attributes, Image
   Sets, structured JSON manifests) and hand back compact summaries rather than dumping
   long transcripts into the main chat.
5. **Reuse shipped primitives.** Build on what Crucible already has instead of duplicating
   it:
   - CPU near-duplicate grouping (`backend/services/near_duplicate_service.py`),
   - Fixed image sets and boolean set algebra (`backend/services/make_set_service.py`,
     `backend/services/image_set_service.py`),
   - Trial-first resumable vision scans (`backend/services/look_for_service.py`),
   - Stage chaining on job completion (`backend/services/run_service.py`),
   - Per-model measured image token sizing (`backend/services/analyst_images.py`,
     `backend/services/vision_probe.py`),
   - Existing Strata unload plumbing (`backend/services/llm_server.py`) and provider
     concurrency limiter (`backend/services/llm_limiter.py`).

## Phased direction (not final)

### Phase 1 — Measurement & harness trials (M13)

Before writing app code, run offline trials on a 200–300 image subset across local and
remote providers to measure real accuracy and throughput cliffs:

- Compare single small images (`384–512 px`) vs. `2×2` and `3×3` contact sheets,
  accounting for Strata's `2048×2048` / `4096`-token vision support alongside providers
  with lower per-image token ceilings.
- Test single-pass structured JSON multi-axis classification (e.g., `category`,
  `camera_angle`, `shot_distance` together) vs. binary questions, including thinking
  models and providers without logprobs/`logit_bias`.
- Measure cell-indexing error rates on contact sheets, reasoning-effort tradeoffs, and
  per-provider defaults.

### Phase 2 — Provider-aware GPU handoff & chat priority (M13)

- Wire provider-aware GPU handoff into Crucible's PyTorch model loader
  (`backend/ml/model_manager.py`) alongside `backend/services/llm_server.py`:
  - **Local Strata:** try elastic VRAM shrink (`POST /v1/vram {"reserve_mib": N}`) for
    lighter PyTorch models (CLIP, scorers) and fall back to `/v1/unload` for heavy ones
    (SAM3, ComfyUI), resetting `/v1/vram` back to `0` after reload.
  - **Other local servers:** best-effort handoff where supported; never block or fail a
    job if a server has no unload API.
  - **Remote / billed providers:** skip GPU handoff completely.
- Evict idle Crucible PyTorch models before starting a local LLM sweep.
- Add interactive-chat priority to `backend/services/llm_limiter.py` so live chat turns
  do not queue behind long background scans.

### Phase 3 — First-class Dataset Attributes, Batch Multi-Axis Tagger & Quota Solver (M13)

- **First-class Dataset Attributes:** structured per-image attributes (for example
  `subject: ["character", "prop"]`, `camera_angle: "low"`, `shot_distance: "close_up"`)
  kept separate from flat manual Labels so messy scans do not clutter manual tags.
  - Usable by **both the user and the Analyst** (persisted across chats, filterable,
    inspectable, and manually editable).
  - Track provenance (manual vs. model/rubric) and staleness when pixels change so manual
    edits are preserved and later chats can reuse already-tagged attributes in seconds.
- **Batch multi-axis vision tagger:** a resumable background job (single job backed by a
  per-image results table, like `look_for_service.py`) that classifies all requested axes
  in one structured pass, with no logprobs/`logit_bias` dependency, adaptive grid/image
  sizing from measured `image_tokens`, and an optional 20–40 image calibration trial.
- **Deterministic multi-axis quota solver:** pure-Python solver (sibling to
  `make_set_service.py`) that selects balanced sets across 2D/3D attribute matrices,
  handles multi-label overlap, maximizes diversity, outputs exact bucket shortfalls, and
  retains a runner-up pool for instant backfill after visual audit.

### Phase 4 — Plan-and-Run Auto Mode (M13)

- **Plan-first approval:** the Analyst inspects the dataset with read-only tools and posts
  a structured **Plan Card** in the chat (what it found, ordered steps, scope, what will
  and will not be modified, estimated image/token cost for billed APIs, and an optional
  calibration pause).
- **Approve once, run freely:** once approved, Crucible chains background jobs and wakes
  the Analyst with compact step manifests until the goal is met — with a single **Stop**
  button, hard step/budget caps, and user preferences for what can auto-run (e.g.,
  analysis/reversible actions vs. destructive actions always requiring confirmation).
- **Chat-first UI:** live step progress and final result links start inside the Chat pane,
  backed by a dedicated DB table so a standalone Tasks/Runs view can be added later
  without changing the backend.
- **Visual audit & backfill:** after the quota solver builds a draft set, the Analyst
  inspects contact sheets, drops mismatches, and backfills from the runner-up pool.

### Phase 5 — LoRA Training Run Tracking & Dataset Iteration Loop (M14)

- Store external LoRA training run records from **AI-Toolkit** and other trainers:
  training config/hyperparameters, linked Crucible Snapshot or Export, checkpoint sample
  images (e.g., step 500, 1000, 1500…), optional loss/run notes, and user ratings.
- Expose training runs, linked dataset distributions (Attributes + captions), and sample
  images to the Analyst so it can diagnose `v1` weaknesses (overfitting, missing angles,
  weak concepts) and help curate `v2`.

### UI placement pass (deferred)

Decide later whether Attributes, saved analysis data, and LoRA Training Runs belong on a
reworked Health page or in a new dedicated sidebar menu once the concrete data shapes
settle.

## Explicitly parked (out of scope for now)

- **Multi-lane parallel job queue & parent/child shard DAGs:** parallelism is low priority
  on a single-GPU machine where PyTorch and local Strata cannot share VRAM anyway. Keep
  the serial `JobQueue` + resumable table-backed jobs unless a real bottleneck appears.
- **Autonomous tool-calling sub-agent swarms:** high complexity (nested tool loops,
  privacy inheritance, budget splitting, rubric drift). Revisit only if Plan-and-Run +
  structured map-reduce leaves clear gaps.

## Open questions (deferred until work begins)

1. Exact contact-sheet grid sizes (`1×1` vs `2×2` vs `3×3`) per provider/model (Phase 1
   measurement).
2. Attribute schema details: typed axes vs. freeform key-values, snapshot mirroring rules,
   and gallery filter ergonomics (Phase 3).
3. Plan Card step grammar, failure/retry behavior mid-plan, and per-provider billed cost
   caps (Phase 4).
4. Exact AI-Toolkit / trainer import format (YAML/JSON configs, sample folder layout,
   checkpoint grouping) (Phase 5).
