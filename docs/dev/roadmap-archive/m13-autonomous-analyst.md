# M13 — Autonomous Analyst & Dataset Attributes

**Status: archive (landed 2026-12-28).** *Record for the M13 line in the
[roadmap](../roadmap.md#landed).* Direction agreed on 2026-12-26 and refined by
[design-review-2026-12-26.md](../analyst-next-plan/design-review-2026-12-26.md) (details in
[analyst-next-plan/README.md](../analyst-next-plan/README.md) and
[phase3-plan.md](../analyst-next-plan/phase3-plan.md)), with Plan-and-Run safety tiers
decided in [decision 27](../decisions/27-analyst-plan-and-run.md). Works across all Crucible
LLM providers (Strata, LM Studio, llama.cpp, Ollama, and billed remote APIs). Subsystem
records live in `docs/dev/attributes.md`, `docs/dev/analyst/plan-and-run.md`,
`docs/dev/export.md`, and `docs/dev/models/residency.md`.

The UI placement pass (Passes A & B) landed on 2026-12-28 and is recorded below alongside
Phases 1–4; see [ui-placement-plan.md](../analyst-next-plan/ui-placement-plan.md).

## The section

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
  ([phase3-plan.md](../analyst-next-plan/phase3-plan.md)):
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
- [x] **Phase 4 — Plan-and-Run Auto Mode** ([decision 27](../decisions/27-analyst-plan-and-run.md)):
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
    `get_guide("plan")`, `/plans` + `/visual-audits` REST routes, and `analyst_trials.py`
    plan conversations ([plan-and-run.md](../analyst/plan-and-run.md)).
  - [x] **PR 3 (`feat/m13-phase4-plan-ui`, 2026-12-28):** Plan Card & visual-audit review
    UI (`PlanCard.tsx`, `VisualAuditReviewModal.tsx`), Settings → Analyst Tier 1 toggle
    (`analyst_plan_allow_tier1`) and plan budget field (`analyst_plan_budget_tokens`),
    unhiding `propose_plan` + `get_guide("plan")` (`PLAN_DRAFTING_ENABLED = True`), review
    fixes (Decisions B–D, Findings 1–12), user docs (`docs/analyst-plan-and-run.md` split
    from `docs/analyst-chat.md`), and Playwright E2E (`frontend/e2e/chat-plan.spec.ts`).
- [x] **UI Placement Pass (Passes A & B, 2026-12-28)**
  ([ui-placement-plan.md](../analyst-next-plan/ui-placement-plan.md)):
  - [x] **Pass A (PR #321):** 240px lifecycle sidebar (`CURATE`, `REFINE`, collapsible
    `AUTOMATE`, `SHIP & ITERATE`) + pinned Utility Dock, complete TopBar breadcrumbs &
    plan/GPU status pills, Settings toggles (`Show Booru Browser in sidebar`, live handoff
    readout), `Runs → Analyst Plans` tab (`GET /datasets/{id}/plans`), and `Export` Recent
    Exports provenance card (`GET /datasets/{id}/exports`).
  - [x] **Pass B (2026-12-28):** Gallery zero-push inline Toolbar Set Pill + Popover
    (`SetScopePill.tsx`, live `part_counts`), removable attribute filter chips + amber
    `Stale (N)` chip + 1-line `.attr-tag` cards + right-click/`Alt+click` Open beside +
    dashed `CLIP est.` + 5-primitive `? PageGuide` legend; `ImageDetail` `AttributesPanel`
    coverage/provenance + `stale_reason` callout + `POST /datasets/{id}/attributes/verify`;
    Health 3-tab scaling (`Findings | Attributes | Content Groups`), `stale_attributes`
    finding + `Re-tag stale…`, 3 bounded collapsible `AttributesTab` panels, and Tab 3
    `ContentSection`; Analyst `ChatStatusStrip`, `@container (max-width: 560px)` thread
    drawer, `PlanCard` tier badges / GPU handoff divider / `/settings?tab=analyst` links,
    and `VisualAuditReviewModal` frame-mode badge.
