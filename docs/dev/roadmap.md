# Roadmap

**Status: living.** The *sequencing* layer: what we are building next, in what order, and
what blocks what. It owns **order and status only** — detailed designs live in their plan
folders (`TRANSIENT_DIRS` in `scripts/check_docs.py`), subsystem specs in `docs/dev/`, and
rationale in [decisions.md](decisions.md).

**How to keep this file clean:**

- Update this file in the same session that lands a milestone, phase, or direction change.
- Keep **Next session** short (at most 5 items, ~250 words) and *replace* it each session.
- Keep **Now** focused on active milestones only: checkboxes for the current milestone,
  one-line destinations for queued milestones.
- Archive finished milestones into `docs/dev/roadmap-archive/` and log one row under
  **Landed**. Put deprioritized details in [roadmap-later.md](roadmap-later.md), not here.

Fixed sections, in order: **Next session**, **Now**, **Waiting**, **Later**, **Landed**.

## Next session (updated 2026-12-26, M13 Phase 2 done)

1. **Kick off M13 Phase 3 (First-class Attributes, Batch Tagger & Multi-Axis Quota Solver):**
   add `attribute_axes` / `image_attributes` + `Image.pixel_tag` staleness + nullable
   `VersionImageState.attributes` mirror (Pass 3b reconcile + PM-029 cross-dataset merge),
   build the resumable multi-axis vision tagger with stratified calibration and unified
   `LlmUsage` (`source="batch_job"`), implement the pure-Python + NumPy MRV quota solver
   with immutable child-set backfill, fold attributes into `breakdown(by="attributes")`,
   and fix the `analyst_guides.py` non-action seam before adding `get_guide("attributes")`
   ([analyst-next-plan/README.md](analyst-next-plan/README.md),
   [design-review-2026-12-26.md](analyst-next-plan/design-review-2026-12-26.md)).
2. **Optional live GPU check for M13 Phase 2:** once you are ready to occupy the GPU with
   Strata, check the real-server edge cases (`docs/dev/comfyui/gpu-handoff.md`): Strata
   `/v1/vram` `reserve_mib` accounting (whether `reserve_mib` already measures free VRAM),
   whether LM Studio's `/api/v1/models/unload` cuts off an in-flight reply during general
   handoff, ComfyUI runs with handoff on/off, the `409` guard during ComfyUI, and chat
   jumping ahead of a caption job.

Earlier handoffs: [roadmap-archive/handoff-2026-12-26.md](roadmap-archive/handoff-2026-12-26.md).

## Now

### Active milestones

| Milestone | Goal | Design / Plan | Status |
|---|---|---|---|
| **M13 — Autonomous Analyst & Dataset Attributes** | Start-to-finish curation across 1,000–10,000+ images across all LLM providers: GPU handoff, first-class Attributes, batch multi-axis tagger, quota solver, Plan-and-Run Auto Mode | [analyst-next-plan/README.md](analyst-next-plan/README.md) | **In progress (Phases 1–2 done; Phase 3 next)** |
| **M14 — LoRA Training Iteration Loop** | Track external LoRA runs (AI-Toolkit and other trainers — configs, linked Snapshots/Exports, checkpoint samples, notes) so the Analyst can guide `v1 → v2` dataset iteration | [analyst-next-plan/README.md](analyst-next-plan/README.md#phase-5--lora-training-run-tracking--dataset-iteration-loop-m14) | Queued after M13 |

### M13 — Autonomous Analyst & Dataset Attributes

Direction agreed on 2026-12-26 and refined by
[design-review-2026-12-26.md](analyst-next-plan/design-review-2026-12-26.md) (details in
[analyst-next-plan/README.md](analyst-next-plan/README.md)). Works across all Crucible
LLM providers (Strata, LM Studio, llama.cpp, Ollama, and billed remote APIs).

- [x] **Phase 1 — Measurement & harness trials (2026-12-26):** built read-only harness
  `backend/scripts/attribute_trials.py` (+ 21 unit tests) and swept 5 models across Gemini,
  Strata 0.2.28, and llama.cpp 2.89 (30 human-labeled smoke + 250 full + stress +
  `visual_audit`); confirmed 5/5 two-point `vision_probe` regimes and locked Phase 3–5
  batching/format defaults (`backend/scripts/attribute_trials_report.md`).
- [x] **Phase 2 — Provider-aware GPU handoff & chat priority (2026-12-26):** verified
  Strata 0.2.28 `/v1/status` + `/v1/vram` (`reserve_mib: null` reset) + `/v1/unload?wait=1`
  contract; unified Strata/LM Studio/Ollama unload & exclusive-GPU `409` chat guard in
  `backend/services/llm_server.py`; wired `ModelManager` async pre-load hook, GPU-thread
  eviction, `settings.max_vram_mb`, `device.empty_cache()` / `mem_free_mb()`, and
  upscaler/GDINO pre-load; upgraded `backend/services/llm_limiter.py` to 2-tier priority +
  `server_root` keying + KV-cache grace + `waiting_for_slot` SSE + `prompt_generator.py`
  coverage; moved Local GPU Handoff to Settings → LLM Providers.
- [ ] **Phase 3 — First-class Attributes, Batch Tagger & Multi-Axis Quota Solver:**
  `single`/`multi` dataset attributes (`Image.pixel_tag` staleness, nullable snapshot
  mirror + Pass 3b reconcile), resumable multi-axis tagger with stratified calibration and
  unified `LlmUsage` billing, and pure-NumPy MRV quota solver with immutable child-set
  backfill.
- [ ] **Phase 3b — Durable export provenance (ahead of M14):** `dataset_exports` table +
  `.crucible-export.json` sidecar in `backend/services/export_service.py` so M13 exports
  survive 30-day job pruning and auto-link when M14 ships.
- [ ] **Phase 4 — Plan-and-Run Auto Mode:** `propose_plan` tool + Plan Card, dedicated
  `analyst_plans` tables (covered by `dataset_busy`), Tier 0 auto-run default + opt-in
  Tier 1 reversible edits (with Undo/snapshot + formal Decision), unified `LlmUsage` caps,
  and resumable `visual_audit` + backfill.
- [ ] **UI placement pass (deferred):** confirm the proposed +1-sidebar-item layout
  (Gallery + Health tab + Runs tab + `Training` item) once data shapes settle.

### M14 — LoRA Training Iteration Loop

Queued after M13; expanded into checkboxes once M13's Attribute and Snapshot links settle
([analyst-next-plan/README.md](analyst-next-plan/README.md#phase-5--lora-training-run-tracking--dataset-iteration-loop-m14)).

## Waiting

None right now. Older held branches and blocked issues were moved to **Later** on
2026-12-26.

## Later

Backlog of deprioritized milestones, parked designs, and low-priority polish. Most older
items here are unlikely to be built soon and may be cut. Long entries live in
[roadmap-later.md](roadmap-later.md).

### Deprioritized milestones & held branches

- **M7 Stage 3 — Dense features for prompt-free subject masks:** untested, undesigned
  ([details](roadmap-later.md#m7-stage-3--dense-features-for-prompt-free-subject-masks),
  [style-embedding-plan/README.md](style-embedding-plan/README.md)).
- **M4 — Rating feature (`feat/m4-rating-port`) + dependent M8 cleanup:** held unmerged;
  carry full rebase/safety checklist if ever revived
  ([details](roadmap-later.md#m4--rating-feature-featm4-rating-port-and-dependent-m8-cleanup),
  [rating-plan/README.md](rating-plan/README.md),
  [cleanup-plan/README.md](cleanup-plan/README.md)).
- **#48 Toggle thumbnails:** M11's remaining issue, waiting on reporter
  ([details](roadmap-later.md#toggle-thumbnails-48)).

### Parked Analyst & queue designs

- **Multi-lane parallel job queue & shard DAGs:** parallelism is low priority on one GPU;
  revisit only if serial queue + resumable table-backed jobs hits a real bottleneck
  ([analyst-next-plan/README.md](analyst-next-plan/README.md#explicitly-parked-out-of-scope-for-now)).
- **Autonomous tool-calling sub-agent swarms:** revisit only if Plan-and-Run + structured
  map-reduce proves insufficient
  ([analyst-next-plan/README.md](analyst-next-plan/README.md#explicitly-parked-out-of-scope-for-now)).
- **"Not this" in look-for CLIP ranking:** unmeasured
  ([details](roadmap-later.md#not-this-in-the-look-for-ranking)).

### Parked features & distribution

- **Duplicates across datasets (#9)** ([details](roadmap-later.md#duplicates-across-datasets)).
- **Face similarity (#90)** ([details](roadmap-later.md#face-similarity)).
- **Add to compare tray** ([details](roadmap-later.md#an-add-to-compare-tray)).
- **Interactive guided walkthrough & tiny bundled sample dataset**
  ([details](roadmap-later.md#in-app-onboarding-guide-and-per-feature-walkthroughs)).
- **Additional install channels** (Pinokio, Stability Matrix, Docker)
  ([details](roadmap-later.md#low-friction-install-pinokio-script-and-additional-channels)).

### Low-priority tech debt & deferred checks

- **Parked scale & throughput designs** (each with its reopen trigger): side table
  ([decision 15](decisions/15-big-columns-stay-in-the-row.md)) and M9 deferred items in
  [scale-plan/README.md](scale-plan/README.md); M10 T6 weight downloads and open questions
  in [throughput-plan/README.md](throughput-plan/README.md).
- **M9 / M10 leftovers:** browser checks for M9 stages 4 & 11
  ([m9-scale-and-data-safety.md](roadmap-archive/m9-scale-and-data-safety.md#left-open));
  direct-call GPU guard and `/pipeline` backup/rename wiring
  ([m10-job-throughput.md](roadmap-archive/m10-job-throughput.md#left-open)).
- **Minor bugs & guards:** `model_manager._load_aesthetic_sync` first-run cache path
  check (`openai/clip-vit-large-patch14` vs `timm/...` progress message only); PNG/WebP
  crop EXIF ([details](roadmap-later.md#crop-box-and-exif-orientation-in-png-and-webp));
  four routes widening `image_ids: []`
  ([details](roadmap-later.md#four-routes-widen-an-empty-id-list)); fixed Tailwind colour
  guard ([details](roadmap-later.md#no-guard-against-fixed-palette-colours)).

## Landed

### Recent releases & milestones (from v1.7.0 onward)

| Date | Shipped | Key links |
|---|---|---|
| 2026-12-26 | **Analyst prompt diet & on-demand guides** (PR #311): fixed prompt and tool schemas cut 28% (~10,200 to ~7,300 tokens per turn); `get_guide(topic)` serves the `recaption` and `content_groups` block syntax on demand | [tool-registry.md](analyst/tool-registry.md), [trial-runs.md](analyst/trial-runs.md#prompt-diet-and-on-demand-get_guide-sweep-2026-12-26) |
| 2026-12-26 | **v1.8.0** (PRs #291–#310): Decision 25 Analyst loop, image sets, near-duplicates, `make_set`, recaption, move-to-folder, ordered browsing, filtered breakdowns, tool-loop limits, re-flagging from stored scores, threshold suggestions; Gallery **Back to my filters** & current-filename search; faster custom content groups; per-model `image_tokens` measurement; M5 legacy import retirement | [decision 25](decisions/25-analyst-tool-limits-and-near-duplicates.md), [decision-25-analyst-loop.md](roadmap-archive/decision-25-analyst-loop.md) |
| 2026-12-26 | **Per-model `image_tokens` measurement** (`feat/measure-image-tokens`): Check vision measures tokens at `max_image_px` (up to 4096 px) with Round 2+ real `tokens_in` safety net | `docs/dev/analyst/images.md`, `docs/dev/analyst/images-chat.md` |
| 2026-12-22–25 | **Decision 25 — Analyst loop, image sets & wider actions** (19 steps, PRs #291–#307): reliable wrap-up, configurable limits, `ChatImageSet`, CPU CLIP `find_near_duplicates`, `make_set`, ordered browsing, `reflag_service.py` | [decision 25](decisions/25-analyst-tool-limits-and-near-duplicates.md), [decision-25-analyst-loop.md](roadmap-archive/decision-25-analyst-loop.md) |
| 2026-12-22 | **v1.7.2** (PRs #289–#290): master-detail Custom content groups editor + Independent mode; Analyst `search_visual`, content-group patch actions with Undo, CPU CLIP text queries; Launcher update check | [decision 22](decisions/22-user-chosen-content-groups.md), [decision 24](decisions/24-analyst-custom-content-groups.md) |
| 2026-12-21 | **v1.7.1**: relocatable installs, in-place `venv` repair, startup dataset-path relocation, pre-migration DB backups, single-instance Windows launcher guard | — |
| 2026-12-20 | **v1.7.0** (PRs #275–#288): Windows Portable Zip & WPF launcher, custom content groups, keyboard shortcuts, Analyst 44-filter expansion, `? Guide` onboarding, scale pass 2 | — |

### Archive index (October to December 2026)

- **Consolidated pre-v1.7.0 summary:**
  [landed-2026-10-to-12.md](roadmap-archive/landed-2026-10-to-12.md).
- **Milestones (M1–M12):**
  [m1-drift-check-upgrade.md](roadmap-archive/m1-drift-check-upgrade.md),
  [m2-claude-md.md](roadmap-archive/m2-claude-md.md),
  [m3-split-queue.md](roadmap-archive/m3-split-queue.md),
  [m5-app-stored-prompts.md](roadmap-archive/m5-app-stored-prompts.md),
  [m6-comfy-automation.md](roadmap-archive/m6-comfy-automation.md),
  [m8-structural-cleanup.md](roadmap-archive/m8-structural-cleanup.md),
  [m9-scale-and-data-safety.md](roadmap-archive/m9-scale-and-data-safety.md),
  [m10-job-throughput.md](roadmap-archive/m10-job-throughput.md),
  [m11-open-enhancements.md](roadmap-archive/m11-open-enhancements.md),
  [m12-dataset-analyst.md](roadmap-archive/m12-dataset-analyst.md),
  [m12-dataset-analyst-followups.md](roadmap-archive/m12-dataset-analyst-followups.md).
- **Executed doc splits:**
  [splits-executed.md](roadmap-archive/splits-executed.md),
  [splits-executed-2026-11.md](roadmap-archive/splits-executed-2026-11.md).
- **Session handoffs:**
  [handoff-2026-11.md](roadmap-archive/handoff-2026-11.md),
  [handoff-2026-11-13.md](roadmap-archive/handoff-2026-11-13.md),
  [handoff-2026-11-14.md](roadmap-archive/handoff-2026-11-14.md),
  [handoff-2026-11-15.md](roadmap-archive/handoff-2026-11-15.md),
  [handoff-2026-11-18.md](roadmap-archive/handoff-2026-11-18.md),
  [handoff-2026-11-19.md](roadmap-archive/handoff-2026-11-19.md),
  [handoff-2026-12-05.md](roadmap-archive/handoff-2026-12-05.md),
  [handoff-2026-12-06.md](roadmap-archive/handoff-2026-12-06.md),
  [handoff-2026-12-07.md](roadmap-archive/handoff-2026-12-07.md),
  [handoff-2026-12-08.md](roadmap-archive/handoff-2026-12-08.md),
  [handoff-2026-12-09.md](roadmap-archive/handoff-2026-12-09.md),
  [handoff-2026-12-10.md](roadmap-archive/handoff-2026-12-10.md),
  [handoff-2026-12-11.md](roadmap-archive/handoff-2026-12-11.md),
  [handoff-2026-12-16.md](roadmap-archive/handoff-2026-12-16.md),
  [handoff-2026-12-17.md](roadmap-archive/handoff-2026-12-17.md),
  [handoff-2026-12-19.md](roadmap-archive/handoff-2026-12-19.md),
  [handoff-2026-12-20.md](roadmap-archive/handoff-2026-12-20.md),
  [handoff-2026-12-22.md](roadmap-archive/handoff-2026-12-22.md),
  [handoff-2026-12-26.md](roadmap-archive/handoff-2026-12-26.md).
