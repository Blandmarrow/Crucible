# Analyst Next Plan — Autonomous Curation, Dataset Attributes & LoRA Iteration

**Status: transient (Exploring — direction agreed 2026-12-26; refined by
[design-review-2026-12-26.md](design-review-2026-12-26.md)).**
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
   long transcripts into the main chat. Similarly, preserve PR #311's ~7,305-token fixed
   prompt baseline by keeping tool schemas lean and flat, gating M14 tools on
   `has_training_runs`, keeping tool specs KV-cache-stable across turns and wakeups, and
   registering new M13/M14 multi-step workflows as concise on-demand guides
   (`≤ 1,500` chars) in `backend/services/analyst_guides.py` (`get_guide(topic)`) rather
   than growing `SYSTEM_PROMPT`.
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

Before writing app code, run offline trials on a 250–300 image stratified subset (after a
fast 30-image smoke gate) across local and remote providers to measure real accuracy and
throughput cliffs (full protocol in
[design-review-2026-12-26.md](design-review-2026-12-26.md#phase-1--measurement--harness-trials)):

- Test a **4-arm layout matrix**: `1×1` (`384–512 px`) vs. **`N×1` multi-image single-call
  batches** (4 separate image parts) vs. aspect-matched `2×2` and `3×3` contact sheets
  (keyed `A1..C3` header strips, never positional arrays), driven by the three vision-encoder
  regimes already measured in [trial-runs.md](../analyst/trial-runs.md) (flat-cost vs.
  low-ceiling-capped vs. area-scaled).
- Test single-pass structured JSON multi-axis classification across `thinking` (`off` /
  `low` / `on`) and `response_format` (`prompt-only JSON` vs. `json_object` vs.
  `json_schema`), watching for silent thinking suppression on HTTP 200.
- Include permutation consistency, majority-contagion sheets, a small Phase 4
  `visual_audit` (`keep | drop`) outlier arm, and a two-point `vision_probe` (`512 px` +
  `max_image_px`) design to auto-select `1x1` / `multi_part` / `contact_sheet`.

### Phase 2 — Provider-aware GPU handoff & chat priority (M13)

- Consolidate local server unload/VRAM control into `backend/services/llm_server.py`
  (Strata `/v1/vram` + `/v1/unload`, plus LM Studio and Ollama logic moved from
  `run_service.py`; skip remote APIs). Verify Strata's `/v1/vram` contract first and treat
  shrink defensively with `torch.cuda.mem_get_info()` fallback to `/v1/unload?wait=1` and
  startup/shutdown `reserve_mib: 0` reset.
- Wire an async pre-load hook into `backend/ml/model_manager.py` (never inside sync
  `_evict_lru` on the GPU thread, and always after HF weight downloads), keep
  `llm_gpu_handoff` opt-in by default (Decision 10), offload `.cpu()` / `empty_cache()`
  strictly via `device.run_on_gpu` (PM-035), and fix existing `device.empty_cache()`
  (`import torch` inside `try`), dead `settings.max_vram_mb`, and `upscaler` / `sam2` GDINO
  loader bypasses.
- Fail fast with HTTP `409` naming the active job if local Strata is `UNLOADED` for an
  exclusive GPU job (ComfyUI, `JoyCaption`, `SAM3`).
- Upgrade `backend/services/llm_limiter.py` to 2-tier priority (`INTERACTIVE` over
  `BACKGROUND`), local `server_root` keying, `interactive_turn(grace_s=2.0)` KV-cache
  protection between tool rounds, and `prompt_generator.py` coverage.

### Phase 3 — First-class Dataset Attributes, Batch Multi-Axis Tagger & Quota Solver (M13)

- **First-class Dataset Attributes:** dataset-scoped typed axes (`single` and `multi` enums
  in v1; defer `number`/freeform text) backed by normalized `image_attributes` rows (no ORM
  relationship on `Image`, no `dataset_id`), `Image.pixel_tag` rotated inside
  `record_in_place` for zero-SQL staleness, nullable `VersionImageState.attributes` mirror
  with Pass 3b reconcile (PM-032), and PM-029 multi-source axis merging on cross-dataset
  moves/copies.
- **Batch multi-axis vision tagger:** resumable job keyed by `(tag_run_id, image_id)`
  (config key `tag_run_id`, never `run_id`), gated on `provider_sends_images` +
  `vision_verdict` (no logprobs), with incremental per-axis tagging (`axes_needed`),
  stratified CLIP/video calibration sampling + click-to-correct disagreement matrix,
  unified `LlmUsage` billing (`source="batch_job"`), and per-cell `1×1` fallback on partial
  sheet failures.
- **Deterministic multi-axis quota solver:** pure-Python + NumPy MRV solver (zero `scipy` so
  CI tests run 100%) enforcing ≤1 pick per `near_duplicate` group jointly with deficits +
  vectorized incremental FPS diversity, extending `ChatImageSet` with `kind="quota_set"`
  and `part="runner_up"` (emitting immutable child sets on backfill).
- **Lean Analyst surface:** reuse `breakdown(by="attributes")` (no separate summary tool),
  keep `attr_filter` compact, register `get_guide("attributes")` (`≤ 1,500` chars), and
  fix the `analyst_guides.py` non-action seam (`privacy` propagation + action vs. workflow
  wording) before adding the first `action=None` guide.
- **Phase 3b — Durable export provenance (ahead of M14):** lightweight `dataset_exports`
  table + `.crucible-export.json` sidecar written by `export_service.py` so M13 exports
  survive 30-day job pruning and auto-link when M14 lands.

### Phase 4 — Plan-and-Run Auto Mode (M13)

- **Plan-first approval (`propose_plan` tool, tools-only):** Plan-and-Run requires tool
  calling (no `--no-tools` inline fallback). Keep `propose_plan`'s JSON schema flat and
  put step recipes in `get_guide("plan")` (`≤ 1,500` chars, fetched on the drafting turn so
  single-turn digesting and `BILLED_MAX_TOOL_ROUNDS = 4` stay clean); validate a
  closed-enum plan (VRAM phase order, `clip_embedding` coverage, unified `LlmUsage` token
  estimates), post a structured **Plan Card** in chat, and gate prompt/guide changes with
  `scripts/analyst_trials.py`.
- **Approve once, run freely (tiered safety):** dedicated `analyst_plans` +
  `analyst_plan_steps` tables (separate from ComfyUI `runs`, covered by `dataset_busy`),
  chaining deterministic steps in Python and waking the Analyst asynchronously only at
  decision boundaries (including post-calibration shortfall extrapolation), keeping wakeup
  turns on the exact same tool schema list as chat turns to preserve the ~7.3k-token prompt
  KV cache. Auto-run Tier 0 (read-only / derived artifacts) by default; make Tier 1
  reversible edits opt-in (**OFF by default**, keeping `ChatAction` Undo + pre-plan
  snapshot, recorded as a formal Decision); always confirm Tier 2 destructive ops.
- **Unified billing & resumable visual audit:** separate `LlmUsage.source`
  (`chat` | `plan_job` | `batch_job`) so batch jobs never lock out chat, with
  `paused_budget` / `paused_error` + **Extend / Resume**. Run `visual_audit` as a resumable
  background step using the shared Phase 1 batching contract and immutable child-set
  backfill.

### Phase 5 — LoRA Training Run Tracking & Dataset Iteration Loop (M14)

- Store external LoRA training run records (`training_runs`, `training_checkpoints`,
  `training_samples`) via a `TrainerImporter` protocol starting with `AIToolkitImporter`
  and `GenericFolderImporter` (auto-linking via `.crucible-export.json`, copying selected
  samples to `{dataset}/.training_runs/{run_id}/samples/` using relative paths +
  `contained_path` + `unlink_retrying`).
- Expose 3 consolidated, tools-only M14 tools — `list_training_runs`,
  `compare_training_runs` (per-field `ContextItem` privacy categories + optional **CLIP
  nearest-neighbor memorization check** against the linked training set's embeddings), and
  `view_training_samples` (single-run or cross-run comparison via the shared Phase 1
  batching contract) — plus `get_guide("training")` (`≤ 1,500` chars), offered only when
  `has_training_runs` is true (behind `numbers`). Update `OTHER_PAGES` in
  `backend/services/analyst_context.py` when the **Training** sidebar page ships.

### UI placement pass (deferred, baseline proposed)

Baseline from [design-review-2026-12-26.md](design-review-2026-12-26.md#phase-5-m14--lora-training-iteration-loop--ui-placement)
(+1 sidebar item total): Attributes in **Gallery** / `ImageDetailPage` + a second tab on
**Health**; Plan-and-Run in **Analyst** (future list as a second tab on **Runs**); one new
sidebar item **Training** below **Export**. Reconfirm once concrete data shapes settle.

## Explicitly parked (out of scope for now)

- **Multi-lane parallel job queue & parent/child shard DAGs:** parallelism is low priority
  on a single-GPU machine where PyTorch and local Strata cannot share VRAM anyway. Keep
  the serial `JobQueue` + resumable table-backed jobs unless a real bottleneck appears.
- **Autonomous tool-calling sub-agent swarms:** high complexity (nested tool loops,
  privacy inheritance, budget splitting, rubric drift). Revisit only if Plan-and-Run +
  structured map-reduce leaves clear gaps.

## Open questions (remaining before coding)

Initial recommendations for the original four questions live in
[design-review-2026-12-26.md](design-review-2026-12-26.md). Remaining items to confirm
when each phase starts:

1. Exact measured accuracy/throughput thresholds for `1×1` vs. `N×1` vs. `2×2`/`3×3` and
   `response_format` modes on thinking models (Phase 1 measurement).
2. Strata `/v1/vram` exact contract across `/v1/unload` + `auto_load`, failure status codes,
   and in-flight wait behavior (verify against local Strata before Phase 2).
3. Formal Decision record for optional Tier 1 auto-execution in Plan-and-Run (Phase 4).
4. Final AI-Toolkit sample filename variants and optional CSV loss schema (Phase 5).
