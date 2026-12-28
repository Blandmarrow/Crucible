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

## Next session (updated 2026-12-28, M13 Phase 4 PR 2 implemented)

1. **M13 Phase 4 PR 3 — Plan Card & visual-audit UI + unhide plan drafting:** build the
   Plan Card (approval, Tier 1 confirmation checkbox, progress, calibration, pause/resume/cancel)
   and visual-audit review UI, add the Settings → Analyst Tier 1 toggle
   (`analyst_plan_allow_tier1`) and plan budget field (`analyst_plan_budget_tokens`), unhide
   `propose_plan` + `get_guide("plan")` (`PLAN_DRAFTING_ENABLED = True`), update user docs
   (`docs/analyst-tools.md`, `docs/analyst-context.md`, `docs/analyst-suggestions.md`,
   `docs/llm-providers.md`, `docs/versioning.md`), and add
   Playwright E2E coverage ([decision 27](decisions/27-analyst-plan-and-run.md),
   [plan-and-run.md](analyst/plan-and-run.md)).
2. **UI placement pass (after Phase 4 shapes settle):** confirm the proposed +1-sidebar-item
   layout before M14 lands.

Earlier handoffs: [roadmap-archive/handoff-2026-12-27.md](roadmap-archive/handoff-2026-12-27.md).

## Now

### Active milestones

| Milestone | Goal | Design / Plan | Status |
|---|---|---|---|
| **M13 — Autonomous Analyst & Dataset Attributes** | Start-to-finish curation across 1,000–10,000+ images across all LLM providers: GPU handoff, first-class Attributes, batch multi-axis tagger, quota solver, Plan-and-Run Auto Mode | [analyst-next-plan/README.md](analyst-next-plan/README.md), [phase3-plan.md](analyst-next-plan/phase3-plan.md) | **In progress (Phases 1–3b + Phase 4 PRs 1–2 done; Phase 4 PR 3 next)** |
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
- [x] **Phase 3 — First-class Attributes, Batch Tagger & Multi-Axis Quota Solver**
  ([phase3-plan.md](analyst-next-plan/phase3-plan.md)):
  - [x] **PR 1 (`feat/m13-phase3-attributes-core`, Stages 1–2):** `attribute_axes` /
    `image_attributes` / `attribute_tag_runs` / `attribute_tag_results` migration
    (`f3b8c2d9a4e1`), `Image.pixel_tag` staleness via `record_in_place`, nullable
    `VersionImageState.attributes` mirror + Pass 3b reconcile, PM-029 cross-dataset merge
    & stale-on-copy derivative hooks, Gallery/Export `attr_filter` + `attr_stale` +
    `image_set`, and `/datasets/{id}/attributes` CRUD/summary/assign API.
  - [x] **PR 2 (`feat/m13-phase3-batch-tagger`, Stage 3):** two-point `vision_probe`,
    shared `vision_batching.py`, unified `LlmUsage` budget isolation (`source="batch_job"`),
    and resumable multi-axis batch tagger with stratified calibration + disagreement matrix.
  - [x] **PR 3 (`feat/m13-phase3-quota-analyst-ui`, Stages 4–5):** pure-NumPy MRV quota
    solver with immutable child-set backfill + nullable `chat_image_sets.chat_id`
    (`a7c9e2b4d6f8`), `analyst_guides.py` seam fix + lean Analyst surface
    (`breakdown(by="attributes")`, `ToolFilter.attributes`, `has_attributes`-gated
    `solve_quota`, `get_guide("attributes")`), and frontend UI (`Health | Attributes` tab,
    Gallery/Detail/SelectionToolbar/Export/VisionCheck) + E2E.
- [x] **Phase 3b — Durable export provenance (2026-12-27):** `dataset_exports` table
  (`backend/models/dataset_export.py`, migration `c8e4f1a2b9d3`, with `version_dirty`
  snapshot-match tracking) + lock-resilient `.crucible-export.json` sidecar (concept
  folder for Kohya/AI-Toolkit, root for Plain; IDs, counts, and `version_dirty` only,
  zero host paths) in `backend/services/export_service.py` (`export_id` returned in
  `result_data`, non-fatal `provenance_warning` on save failure) so M13 exports survive
  30-day job pruning and auto-link when M14 ships.
- [ ] **Phase 4 — Plan-and-Run Auto Mode** ([decision 27](decisions/27-analyst-plan-and-run.md)):
  - [x] **PR 1 (`feat/m13-phase4-plan-core`, 2026-12-28):** `analyst_plans` /
    `analyst_plan_steps` / `visual_audit_runs` / `visual_audit_results` migration
    (`d4e9a1b7c3f2`) + `analyst_plan_allow_tier1` / `analyst_plan_budget_tokens` settings,
    Decision 27 safety tiers, layered `dataset_busy` + plan-scoped holds + versioning write
    guards (with `apiErrorDetail` 409 toasts), two-stage job-queue settlement & cancel
    hooks, startup plan/audit reconcilers, and resumable `visual_audit_service.py` with
    `LlmUsage` (`source="plan_job"`, `plan_id`) isolation.
  - [x] **PR 2 (`feat/m13-phase4-plan-executor`, 2026-12-28):** plan state machine &
    deterministic step executors (`analyst_plan_service.py`), Tier 1 Undo wrapper
    (`ChatAction`/`ChatActionChange` + `source="analyst_plan"` pre-plan snapshot),
    KV-cache-preserving async wakeups (`chat_runner.run_plan_wakeup`), `propose_plan` +
    `get_guide("plan")` (gated behind `PLAN_DRAFTING_ENABLED = False` until PR 3 ships the
    Plan Card UI), `/plans` + `/visual-audits` REST routes, and `analyst_trials.py` plan
    conversations ([plan-and-run.md](analyst/plan-and-run.md)).
  - [ ] **PR 3:** Plan Card & visual-audit review UI, Settings → Analyst Tier 1 toggle
    (`analyst_plan_allow_tier1`) and plan budget field (`analyst_plan_budget_tokens`),
    unhiding `propose_plan` + `get_guide("plan")` (`PLAN_DRAFTING_ENABLED = True`), user
    docs, and Playwright E2E.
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
  [handoff-2026-12-26.md](roadmap-archive/handoff-2026-12-26.md),
  [handoff-2026-12-27.md](roadmap-archive/handoff-2026-12-27.md).
