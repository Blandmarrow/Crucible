# Analyst Roadmap Design Review (2026-12-26)

**Status: transient (design review accompanying [README.md](README.md)).**
Read-only architectural pass over M13 (Phases 1–4) and M14 (Phase 5) against Crucible's
shipped code, invariants ([CLAUDE.md](../../../CLAUDE.md)), [postmortems.md](../postmortems.md),
and [decisions.md](../decisions.md). Delete alongside this folder once all phases ship or
are dropped.

## 1. Settled Direction Picks (2026-12-26)

1. **Strata `/v1/vram` contract (Phase 2):** Verify Strata's exact behavior across
   `/v1/unload` + `auto_load` before coding Phase 2. Treat `/v1/vram` defensively in
   Crucible — verify actual free VRAM via `torch.cuda.mem_get_info()` afterward, fall back
   to `/v1/unload?wait=1` if insufficient, and reset `reserve_mib: 0` on startup/shutdown.
2. **Live chat during exclusive GPU jobs (Phase 2):** Fail fast with HTTP `409` naming the
   active job (ComfyUI, `JoyCaption`, `SAM3`) when local Strata is `UNLOADED`, rather than
   queuing chat behind a 10–30 minute exclusive GPU run. Keep short slot queuing strictly
   for LLM-to-LLM contention in `backend/services/llm_limiter.py`.
3. **Auto-running edits in Plan-and-Run (Phase 4):** Auto-run Tier 0 (read-only / derived
   artifacts) by default; make Tier 1 reversible edits opt-in (**OFF by default**), still
   writing linked `ChatAction` + `ChatActionChange` rows for Undo plus a pre-plan snapshot.
   Keep destructive Tier 2 ops permanently gated behind manual confirmation, and record a
   formal Decision entry amending Analyst Invariant #2 before shipping Tier 1 auto-run.
4. **Early export provenance (post-Phase 3, ahead of M14):** Ship `dataset_exports` +
   `.crucible-export.json` right after Phase 3 (~150 lines, zero M14 UI) so exports made
   during M13 survive the 30-day `BackgroundJob` prune and auto-link when M14 ships.
5. **Prompt budget, `get_guide`, and tools-only boundary (Phases 3–5, post-PR #311):**
   Preserve PR #311's ~7,305-token fixed baseline (29,222 chars total; ~4,700 tokens across
   15 tool JSON schemas). Keep M13/M14 tool schemas lean and flat, move multi-step recipes
   into on-demand `get_guide(topic)` guides (`≤ TOOL_RESULT_MIN_CHARS = 1,500` chars),
   treat Plan-and-Run (Phase 4) and M14 training analysis (Phase 5) as **tools-only** (no
   `--no-tools` inline fallback), gate M14 tools on `has_training_runs` under `numbers`,
   and keep tool specs byte-identical across turns (including Phase 4 wakeups) to protect
   prompt KV caches.

## 2. Prioritized Recommendation Table

| Priority | Recommendation | Phase(s) | Why It Matters |
|---|---|---|---|
| **Must-fix** | Offload `model_manager` `.cpu()` / `empty_cache()` **strictly on `device.run_on_gpu`**, never the default executor | P2 | Prevents PM-035 (~3 GB stranded CUDA contexts) and `test_gpu_executor_guard.py` CI failures. |
| **Must-fix** | Fix `device.empty_cache()` (`import torch` inside `try`), wire dead `settings.max_vram_mb`, and move GPU handoff out of sync `_evict_lru` onto an async pre-load hook | P2 | Prevents torch-free CI crashes, respects configured VRAM caps, and avoids sync/async deadlocks or premature unloads before HF downloads. |
| **Must-fix** | Keep `llm_gpu_handoff` opt-in by default (Decision 10) and gate local-Strata chat with `409` during exclusive GPU jobs | P2 | Prevents Strata `auto_load` OOM collisions during ComfyUI / `JoyCaption` runs while preserving Decision 10 for multi-GPU / tunneled setups. |
| **Must-fix** | Add `source` (`chat` / `plan_job` / `batch_job`) + nullable `plan_id` / `job_id` to `LlmUsage`, separating chat caps from plan/batch caps | P3–P4 | Prevents silent billed-API cost leaks (PM-037) and prevents a 10k-image tagger job from exhausting `analyst_chat_budget_tokens` and locking out chat. |
| **Must-fix** | Add `Image.pixel_tag` updated in `record_in_place`, nullable `VersionImageState.attributes` (no server default) + Pass 3b reconcile + PM-029 multi-source axis merge on `batch_move_dataset` | P3 | Prevents PM-010, PM-013, PM-016, PM-029, and PM-032 across crops, restores, and cross-dataset moves. |
| **Must-fix** | Keep `ChatImageSet` **immutable** (emit child set on visual-audit backfill) and key tagger results by `(tag_run_id, image_id)` (never `job_id`, never `config["run_id"]`) | P3–P4 | Preserves `[[filter:N]]` chat history integrity, `job_retry`, calibration-to-full continuation, and budget-extend resumability. |
| **Must-fix** | Record a formal Decision for Tier 1 plan auto-execution, keep `ChatAction`/`ChatActionChange` rows for Undo, bind `propose_plan` drafts to message commit, and cover active plans in `dataset_busy` | P4 | Preserves Analyst Invariant #2 auditability/Undo and blocks mid-plan dataset mutations/restores during inter-step wakeups. |
| **Must-fix** | Enforce per-field `ContextItem` privacy categories on attribute rubrics, `quota_set`s, and M14 `dataset_summary_json`; use relative paths + `contained_path` + `unlink_retrying` for `.training_runs/` | P3–P5 | Preserves Analyst Invariant #1 (256-combo matrix), PM-014, PM-015, PM-021, and PM-025. |
| **Must-fix** | Fix the `backend/services/analyst_guides.py` non-action guide seam (pass `privacy` into `guide_index_prompt`, split action-guide vs. workflow-guide wording, and generalize `get_guide`'s tool description in `backend/services/analyst_tools/schemas.py`) before adding the first `action=None` guide | P3–P5 | Prevents advertising privacy-withheld workflow guides via `analyst_actions.prompt_section`'s current `privacy=None` call and removes the `"they are actions, not tools"` contradiction for `propose_plan` / M14 tools. |
| **High-ROI** | Add **`N×1` multi-image single-call arm**, **visual-audit arm**, and **30-image smoke gate** to Phase 1; drive batch mode (`1x1` / `multi_part` / `contact_sheet`) from **two-point `vision_probe`** | P1–P5 | Prevents crushing low-ceiling local models (260–291 tok) into unreadable contact sheets while keeping 4× savings on flat-cost APIs (Gemini ~1,089 tok). |
| **High-ROI** | Add 2-tier priority (`INTERACTIVE` / `BACKGROUND`), `server_root` local keying, and `interactive_turn(grace_s=2.0)` KV-cache shield to `backend/services/llm_limiter.py` | P2 | Stops 15–45 s inter-round chat stalls and avoids evicting 15k–30k token prompt caches on single-slot local servers. |
| **High-ROI** | **Stratified CLIP/video calibration sampling**, **click-to-correct disagreement matrix**, and **post-calibration shortfall extrapolation** | P3–P4 | Catches bad rubrics and infeasible quotas on 30 images instead of after tagging 10,000. |
| **High-ROI** | **Incremental per-axis tagging** (`axes_needed` diffing via `pixel_tag` + `rubric_hash`) + unified pre-run token/time estimator | P3–P4 | Zero wasted re-tagging when adding a new axis later; consistent upfront cost previews. |
| **High-ROI** | **Pure-Python + NumPy MRV quota solver** (zero `scipy`) enforcing 1-per-`near_duplicate` group jointly with deficits + incremental FPS diversity | P3 | Runs in <100 ms, stays 100% CI-tested (`backend/requirements-ci.txt` lacks `scipy`), and avoids pre-pruning rare buckets. |
| **High-ROI** | Ship **`dataset_exports` + `.crucible-export.json`** right after Phase 3 and add **CLIP nearest-neighbor memorization check** in M14 | P3b / P5 | Captures real `v1` export lineage before 30-day job pruning and flags exact training-image memorization objectively. |
| **High-ROI** | Enforce a **lean tool-schema budget & KV-cache prefix stability** (fold attributes into `breakdown`, flat `propose_plan` schema + `get_guide`, 3 consolidated M14 tools gated by `has_training_runs` under `numbers`, identical tool specs on Phase 4 wakeups) | P3–P5 | Preserves PR #311's ~2,900-token fixed-prompt savings on ordinary chats and avoids re-prefilling ~7.3k fixed tokens on wakeup turns. |
| **High-ROI** | Keep every new M13/M14 `get_guide` entry `≤ TOOL_RESULT_MIN_CHARS` (1,500 chars), parallel-fetchable inside `BILLED_MAX_TOOL_ROUNDS = 4`, and tolerant of single-turn digest compression (`- Guide: <topic>`), gated via `scripts/analyst_trials.py` | P3–P5 | Keeps guides untruncated on tight windows (`backend/tests/test_analyst_guides.py`), avoids burning billed rounds, and prevents multi-turn planning drift. |
| **Defer / Skip** | `number` & standalone `boolean` attribute kinds, IPF/Sinkhorn + 1-opt solver polish, `/app-data` axis templates, `KohyaImporter` & `tfevents` parser, 3rd limiter tier (`AUTO_AGENT`), standalone Tasks/Runs sidebar page | All | YAGNI bloat; lean alternatives cover ~95% of M13–M14 value with clean extension seams. |

## 3. Existing Shipped Bugs & Gaps Uncovered

Clean these up alongside the phase that touches each file (or earlier as quick standalone
fixes where noted):

1. **`backend/ml/device.py` (`empty_cache()`):** `import torch` sits outside `try`, raising
   `ModuleNotFoundError` when `evict_all()` runs on torch-free installs/CI
   (`backend/services/run_service.py`).
2. **`backend/ml/model_manager.py`:** Module-level `model_manager = ModelManager()` ignores
   `settings.max_vram_mb` (hardcoded `20000`).
3. **Loader bypasses & premature eviction (Phase 2):** `backend/ml/upscaler.py`
   (`_ensure_upscaler_loaded`) and `backend/ml/sam2_predictor.py` (`_ensure_gdino`, ~700 MB)
   bypass `ModelManager`; `load_florence2`, `load_paligemma2`, and `load_joycaption` call
   `_evict_lru()` *before* multi-minute HuggingFace weight downloads.
4. **LLM limiter bypass & keying gaps (Phase 2):** `backend/ml/prompt_generator.py` bypasses
   `llm_limiter.slot`; `backend/services/llm_limiter.py` keys limits by `provider_id` rather
   than local `server_root` (two local provider rows for the same server bypass
   `max_concurrent`), and `backend/services/chat_runner/` releases its slot between tool
   rounds (allowing background scans to steal the slot and evict the chat KV cache).
5. **Billing ledger & rowid gaps (Phase 3–4):** `backend/services/look_for_service.py`,
   `backend/services/caption_check.py`, and `backend/routers/captioning.py` skip `LlmUsage`
   rows and daily token budgets (PM-037); `LookForRun.chat_action_id` is an un-FK'd integer
   subject to SQLite rowid reuse after chat deletion (PM-039).
6. **No persistent export record (Phase 3b / M14):** `backend/services/export_service.py`
   writes only a `BackgroundJob` pruned after 30 days, losing exported `image_ids` and
   linked `DatasetVersion` lineage.
7. **Latent `analyst_guides.py` non-action seam (Phase 3–4):**
   `backend/services/analyst_actions/registry.py::prompt_section` calls
   `analyst_guides.guide_index_prompt(action_names=all_names)` with `privacy=None`. That is
   safe today only because both shipped guides (`recaption`, `content_groups`) have
   `action != None` and inherit filtering from `action_names`. Adding any `action=None`
   workflow guide whose `needs` goes beyond `numbers` (e.g., `identity`) would advertise it
   in the system prompt even while `tool_specs(privacy)` withholds it — and both
   `guide_index_prompt` and `get_guide`'s tool description in
   `backend/services/analyst_tools/schemas.py` currently describe all guides as text-block actions
   (`"they are actions, not tools — never call them as tools"`).

## 4. Phase-by-Phase Technical Notes

### Phase 1 — Measurement & Harness Trials

- **Three vision-encoder regimes already measured (`docs/dev/analyst/trial-runs.md`):**
  - *Flat-cost:* Gemini 2.5 Flash (~1,089 px-tokens across `256`–`2048` px).
  - *Low-ceiling-capped:* Gemma 4 12B (`llama.cpp`, 260 tok), Qwen 4 35B-A3B (Strata, 291 tok).
  - *Area-scaled:* Qwen 3.8 27B (`llama.cpp`, 259 @ 512 px → 1,027 @ 1024 px → 2,119 @ 2048 px).
  - Packing `2×2` or `3×3` sheets on low-ceiling models crushes cells to 29–72 tokens. On
    area-scaled models, 4 separate 512×512 parts cost identical tokens to a 1024×1024 `2×2`
    sheet with zero indexing error or aspect distortion.
- **4-arm matrix:** `1×1` (384–512 px) vs. `N×1` multi-image single-call batch (4 separate
  parts) vs. `2×2` sheet vs. `3×3` sheet; crossed with `thinking` (`off` / `low` / `on`) and
  `response_format` (`prompt-only JSON` vs. `json_object` vs. `json_schema`). Do **not**
  assume `json_schema` is safe on thinking models: grammar constraints on `llama.cpp` / LM
  Studio can suppress `<think>` while returning HTTP 200.
- **Contact-sheet spec (when selected):** Aspect-matched grid cells (no square crop or
  letterbox waste), dedicated header strip outside image pixels (`A1`, `B1`, …), and keyed
  JSON objects (`{"A1": {...}}`), never positional arrays.
- **Harness additions:** 30-image fail-fast smoke gate (~2 min) before the full 250–300
  image stratified sweep (≥15–20 human-checked positives per rare class); permutation
  consistency + majority-contagion sheets; a small Phase 4 `visual_audit` (`keep | drop`)
  arm; optional `"uncertain": bool` two-tier cascade check; and local `max_concurrent=1` +
  `4×1` vs. `max_concurrent=2..4` + `1×1` KV-cache test.
- **Shared batching contract (P1 → P3, P4, P5):** Extend `backend/services/vision_probe.py`
  with a two-point check (`512 px` + `max_image_px`) to classify models automatically into
  `1x1` | `multi_part` | `contact_sheet`, consumed identically by the Phase 3 tagger,
  Phase 4 `visual_audit`, and Phase 5 `view_training_samples`.
- **Chat prompt baseline (unaffected by PR #311):** Offline Phase 1 trials use a standalone
  classification prompt rather than the Analyst chat prompt, so PR #311 does not alter the
  Phase 1 protocol. PR #311's 41-conversation `scripts/analyst_trials.py` sweep serves as
  the live regression gate whenever Phases 3–5 touch Analyst prompts, guides, or tools.

### Phase 2 — Provider-Aware GPU Handoff & Chat Priority

- **Consolidate local server control in `backend/services/llm_server.py`:** Move LM Studio
  (`/api/v1/models/unload`) and Ollama (`keep_alive: 0`) unload logic out of
  `backend/services/run_service.py` into `llm_server.py` alongside Strata (`/v1/vram`,
  `/v1/unload`). Skip remote providers (`_is_remote`). Promote `llm_gpu_handoff` out of
  Settings → ComfyUI to a general GPU/VRAM section, keeping default `False` (Decision 10).
- **Async pre-load hook + Strata state machine (`FULL` ↔ `SHRUNK(N)` ↔ `UNLOADED`):**
  - Run `await llm_server.prepare_gpu_for_pytorch(needed_mb)` on the event loop *after* HF
    download checks and *before* GPU allocation (covering `upscaler` and adding GDINO's
    ~700 MB to `sam2`). No-op if `device.mem_free_mb() > needed_mb + 1024`.
  - Compute `reserve_mib = _used_vram() + needed_mb + 1024` (covering PM-035's ~640 MiB CUDA
    context + allocator headroom). Reset `reserve_mib: 0` only when `model_manager` has zero
    resident/leased models (plus startup/shutdown and rollback).
  - Evict idle PyTorch models strictly on `await device.run_on_gpu(...)` (never default
    executor, PM-035) before local LLM sweeps. Default `clip_text_on_cpu = True` when local
    LLM handoff is enabled.
- **2-tier `backend/services/llm_limiter.py`:** `INTERACTIVE = 0` (chat + UI probes) over
  `BACKGROUND = 1` (scans, captioning, `prompt_generator`, tagger, plan background work),
  keyed by `server_root(base_url)` (`min(max_concurrent)`) for local servers and
  `provider_id` for remote APIs. Add `interactive_turn(key, grace_s=2.0)` around
  `chat_runner._execute` (timer started on slot release inside `try/finally`) to protect
  prompt caches between tool rounds, plus SSE `waiting_for_slot` feedback after 500 ms.

### Phase 3 — First-Class Attributes, Batch Tagger & Quota Solver

- **Lean Attribute schema (no ORM relationship on `Image`):**
  - `attribute_axes`: UUID PK, `dataset_id` (CASCADE), unique normalized `(dataset_id, key)`,
    `display_name`, `kind` (`single` | `multi` only in v1 — defer `number` and standalone
    `boolean`), `allowed_values: JSON`, `rubric: Text`, `rubric_hash: String(16)` SHA-256.
  - `image_attributes`: one row per `(image_id, axis_id, value_key)` with composite index
    `(axis_id, value_key, image_id)`, `source` (`manual` | `model`), `confidence`, `model`,
    `rubric_hash`, `pixel_tag`, `tag_run_id` (no FK). No `dataset_id` column.
- **PM-013-safe staleness via `Image.pixel_tag`:** Add non-deferred `Image.pixel_tag`
  (mirrored on `VersionImageState`, not diffed, in `_PIXEL_QUALIFIERS`), rotated purely in
  memory inside `backend/utils.py::record_in_place`. Staleness is pure SQL comparison
  (`pixel_tag != Image.pixel_tag` or `source == 'model' AND rubric_hash != axis.rubric_hash`).
- **Snapshot mirroring & rebuild paths:** Nullable `VersionImageState.attributes` JSON with
  no server default (`NULL` = pre-Phase-3 snapshot), keyed canonically by `axis_key`, diffed
  on `(axis_key, values)` only, reconciled in Pass 3b on failed file restores (PM-032).
  Cross-dataset copy/move/duplicate must group by `source_dataset_id` (PM-029), upsert/merge
  destination axes by `key` (surfacing `kind` conflicts), and remap `axis_id`s, guarded by a
  new structural test mirroring `backend/tests/test_labels_survive_rebuild_paths.py`.
- **Gallery/export filtering:** Shared `attr_filter` JSON clause array + `attr_stale` across
  `/images/`, `/count`, `/ids`, `FilterSpec`, and `backend/routers/export.py`, using
  uncorrelated `Image.id IN (SELECT ...)` with strict validation caps (max 20 clauses, max
  50 values) and faceted per-axis popovers hidden when a dataset has 0 axes.
- **Batch Multi-Axis Vision Tagger:**
  - Gate on `provider_sends_images` + `vision_verdict`, **never** `caption_check.check_eligible`.
  - Tables: `attribute_tag_runs` (UUID PK, frozen `axes_snapshot`, `last_job_id`,
    `overwrite_manual=False`) and `attribute_tag_results` keyed by `(tag_run_id, image_id)`
    (never `job_id`, and job config key `tag_run_id`, never `run_id`).
  - Incremental per-axis tagging (`axes_needed` via `pixel_tag` + `rubric_hash`); stratified
    CLIP/video calibration sampling with click-to-correct disagreement matrix; per-cell `1×1`
    retry on partial contact-sheet failures; `RETRY_CAP_FACTOR=4` on length cutoffs; bounded
    429 backoff + adaptive concurrency floor (`1`).
  - Privacy: reject out-of-vocab text at parse time; gate axis names/values/rubric prose
    under `identity` + `_clean()`; tag `quota_set` and `attr_filter` sets with `"identity"`
    in `spec_query_privacy_categories`.
- **Pure-Python + NumPy MRV Quota Solver (<100 ms for 10k images, zero `scipy`):**
  - Reuse `make_set_service._eval_spec_ids`, `_midrank_percentiles`, and
    `near_duplicate_service.compute_near_duplicates_sync`.
  - Count supply in distinct `dup_group_id`s; enforce ≤1 selected image per `dup_group_id`
    jointly with deficits via MRV scarcest-constraint greedy + vectorized incremental FPS
    diversity (`max_sim = np.maximum(max_sim, X @ X[i*])`). Skip IPF/Sinkhorn and 1-opt
    polish in v1.
  - Extend `ChatImageSet` with `kind="quota_set"` and `part="runner_up"`. Emit a **new
    immutable child `ChatImageSet`** on backfill so earlier `[[filter:N]]` chips stay stable.
    Add one-click **"Save as Label"** and **"Export this Set"**.
- **Analyst surface & prompt budget (PR #311 alignment):** Reuse
  `breakdown(by="attributes")` for aggregate attribute summaries rather than adding a
  separate summary tool, and keep `attr_filter` clauses concise inside `_FILTER_SCHEMA`.
  Register compact `get_guide("attributes")` (`≤ TOOL_RESULT_MIN_CHARS = 1,500` chars) for
  rubric, tagging, and quota guidance instead of expanding `SYSTEM_PROMPT` / `TOOLS_PROMPT`,
  and fix the `analyst_guides.py` non-action seam (`privacy` propagation + action vs.
  workflow wording in `guide_index_prompt` and `get_guide`'s tool description) before
  landing the first `action=None` guide.

### Phase 4 — Plan-and-Run Auto Mode

- **Dedicated `analyst_plans` + `analyst_plan_steps` tables (UUID PKs):** Keep `runs` /
  `run_service.py` ComfyUI-specific. Generalize `job_queue.py::_after_terminal` to a small
  config-namespace hook registry (`analyst_plan_id` / `analyst_plan_step_id`), settle queued
  cancellations immediately in `DELETE /jobs/{id}`, add `reconcile_interrupted_plans()` in
  `main.py` lifespan, and include active (`running` / `waking`) plans in `dataset_busy`.
  Auto-pause immediately on provider, privacy, or pinned `axes_rubric_hashes` drift.
- **`propose_plan` read-only tool (tools-only, flat schema + `get_guide("plan")`):**
  Plan-and-Run requires tool calling (no `--no-tools` inline fallback). Keep
  `propose_plan`'s JSON schema flat and concise to preserve PR #311's ~7.3k-token fixed
  baseline, moving step recipes, VRAM ordering rules, and shortfall guidance into
  `get_guide("plan")` (`≤ TOOL_RESULT_MIN_CHARS = 1,500` chars). Validate closed-enum steps
  (~7–8 kinds), VRAM phase ordering (checking `clip_embedding` coverage as well as
  `scores_stale`), and dry-run counts/token estimates inside the tool loop so the model
  self-corrects in-turn; persist a single draft bound to `(chat_id, message_id)` on message
  commit. Because earlier tool results compress to a digest (`- Guide: plan`) on later
  turns, guide/index wording and new `scripts/analyst_trials.py` cases must ensure the
  model fetches `get_guide("plan")` on the turn it calls `propose_plan` (pairing it in
  parallel with discovery calls in Round 1 to stay inside `BILLED_MAX_TOOL_ROUNDS = 4`).
- **Deterministic chaining + selective async wakeups:** Chain `ensure_scores` → `deduplicate`
  → `tag_attributes` → `solve_quota` in Python; wake the Analyst via `asyncio.create_task`
  (never awaited in `_after_terminal`) only at decision boundaries (post-calibration
  shortfall extrapolation, severe shortfall, visual audit summary, error, completion) with
  a `≤2 KB` manifest via `analyst_context.build_context`. Keep wakeup turns on the exact
  same system prompt and tool schema list as interactive turns so local servers reuse the
  ~7.3k-token prompt KV cache instead of re-prefilling it.
- **Resumable `visual_audit` step:** Background job using the shared Phase 1 batching
  contract (`A1..C3` headers when sheets are used), strict per-item JSON
  (`keep | drop | flag_retag`), immutable child `ChatImageSet` backfill (max 2 rounds).
- **Unified `LlmUsage` ledger & caps:** Add `source` (`chat` | `plan_job` | `batch_job`) +
  nullable `plan_id` / `job_id` (`ON DELETE SET NULL`). Scope `analyst_chat_budget_tokens`
  to `source="chat"`; enforce `max_plan_tokens` on `plan_id`; pre-check global
  `analyst_daily_budget_tokens` headroom before approval. Hitting a cap or repeated error
  transitions to `paused_budget` / `paused_error` (preserving completed work) with
  **Extend cap / Resume / Skip / Cancel**. USD estimates remain opt-in via user-entered
  per-1M token fields on `OpenAIProvider`.

### Phase 5 (M14) — LoRA Training Iteration Loop & UI Placement

- **Phase 3b (`dataset_exports` + `.crucible-export.json`):** Written at the end of
  `export_service._run_export_loop` (IDs + counts only in the sidecar, zero host paths) so
  trainer imports auto-link the exact Dataset, Export, and Snapshot.
- **Data model (`training_runs`, `training_checkpoints`, `training_samples`):** Link
  `parent_run_id`, `version_id`, `export_id`, frozen `dataset_summary_json`, normalized
  `parsed_hyperparams_json`, and UI-only `raw_config_text` (never sent to LLM). Copy
  selected samples into `{dataset}/.training_runs/{run_id}/samples/`, storing **relative
  paths only**, resolved via `contained_path`, added to `_DATASET_LAYOUT_DIRS` and
  `disk_exclude`, skipped on `duplicate_dataset`, and deleted via `unlink_retrying` +
  frontend unmount (PM-014, PM-015, PM-021, PM-025).
- **Importers (v1):** `TrainerImporter` protocol with `AIToolkitImporter` (`yaml.safe_load`
  with 512 KB cap, step/prompt pairing, `.crucible-export.json` auto-link) and
  `GenericFolderImporter` (step-regex preview + optional YAML/JSON/manual hyperparams +
  optional CSV loss + selective checkpoint import). Always preview before copying samples.
  Defer `KohyaImporter` and `tfevents` parsing until requested.
- **Analyst M14 tools (tools-only, consolidated & dataset-gated):** Consolidate M14 to 3
  tools — `list_training_runs`, `compare_training_runs` (emitting `numbers`, `identity`,
  `tags`, `notes`, `prompts` under separate `ContextItem` categories, plus an optional
  **CLIP nearest-neighbor memorization check** against the linked training set's vectors
  flagging cosine > 0.92 with culprit `[[image:N]]` links), and `view_training_samples`
  (supporting both single-run inspection and cross-run comparison using the shared Phase 1
  batching contract). Offer M14 tools and `get_guide("training")` (`≤ 1,500` chars) only
  when `has_training_runs` is true (behind `numbers`) so datasets with 0 runs pay zero
  schema overhead while active chats retain a stable KV-cache prefix. Update `OTHER_PAGES`
  in `backend/services/analyst_context/contracts.py` when the **Training** sidebar page ships, and
  gate the additions with `scripts/analyst_trials.py` cases.
- **UI placement baseline (+1 sidebar item total):** Attributes browse/filter/edit in
  **Gallery** / `ImageDetailPage` / `SelectionToolbar`, aggregate matrices + schema in a
  second tab on **Health** (`Findings` | `Attributes & Groups`); Plan-and-Run chat-first in
  **Analyst** (future list as a second tab on **Runs**); one new sidebar item **Training**
  below **Export**.
