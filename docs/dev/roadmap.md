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

## Next session (updated 2026-12-29)

1. **Settings & Pipeline Hardening — Pass 1 (clear bugs & data safety):** land Slices
   1A (Settings tab-scoped Reset, Bulk Edit cross-dataset selection & 0-flag Upscale/LUT
   guards, Florence-2 detection scope), 1B (WebP in-place quality & Export `.tif`/`.webp`/JPEG
   fixes), and 1C (captioning `contained_path`, `vision_probe` gate, `LookForRun.config`
   refresh, WD14 `/run` & `ImageDetailPage`, `append_tags` double-join, truncation/thinking
   leaks, `/pipeline` `done_items` & `0/N images`) —
   [settings-audit-plan/README.md](settings-audit-plan/README.md#pass-1--clear-bugs--data-safety-fixes).
2. **Settings & Pipeline Hardening — Pass 2 (image caps, token ceilings & UI transparency):**
   implement [decision 28](decisions/28-provider-caps-and-captioning-defaults.md) across
   Slices 2A (honest `max_image_px` in Check/Look-for & `1×1` Tagger/Visual Audit, Ollama
   Settings controls, `LANCZOS`, `ResolutionPicker` warnings/fixes) and 2B (hard `max_tokens`
   ceiling, probe/chat timeout alignment, `Send images` in Captioning, prose-only
   `strip_underscores`) —
   [settings-audit-plan/README.md](settings-audit-plan/README.md#pass-2--image-size-caps-token-ceilings-timeouts--ui-transparency).
3. **Settings & Pipeline Hardening — Pass 3 (polish & cleanup):** align `ImageDetailPage`
   captioning & hidden style/prompt controls, retire dead `.env` keys, and close minor
   UI/schema mismatches —
   [settings-audit-plan/README.md](settings-audit-plan/README.md#pass-3--polish-cleanup--minor-mismatches).
4. **M14 — LoRA Training Iteration Loop (Phase 5 kickoff):** resumes after Hardening lands
   (`training_runs` / importers / CLIP memorization check, `Training` page UI, Analyst
   training tools) —
   [analyst-next-plan/README.md](analyst-next-plan/README.md#phase-5--lora-training-run-tracking--dataset-iteration-loop-m14).

Earlier handoffs: [roadmap-archive/handoff-2026-12-28.md](roadmap-archive/handoff-2026-12-28.md).

## Now

### Active milestones

| Milestone | Goal | Design / Plan | Status |
|---|---|---|---|
| **Settings & Pipeline Hardening (Pre-M14)** | Fix all 11 verified handover issues and 22 newly audited hidden caps, silent overrides, and Settings/Bulk Edit/Export/Captioning mismatches | [settings-audit-plan/README.md](settings-audit-plan/README.md), [decision 28](decisions/28-provider-caps-and-captioning-defaults.md) | Next up (Pass 1 ready) |
| **M14 — LoRA Training Iteration Loop** | Track external LoRA runs (AI-Toolkit and other trainers — configs, linked Snapshots/Exports, checkpoint samples, notes) so the Analyst can guide `v1 → v2` dataset iteration | [analyst-next-plan/README.md](analyst-next-plan/README.md#phase-5--lora-training-run-tracking--dataset-iteration-loop-m14), [ui-placement-plan.md § 4](analyst-next-plan/ui-placement-plan.md#4-m14-training-ui-blueprint-ships-in-m14-not-m13-pass) | Queued after Hardening |

### Settings & Pipeline Hardening (Pre-M14)

Full inventory (handover 1.1–2.5 + new findings N1–N22) and per-slice approaches live in
[settings-audit-plan/README.md](settings-audit-plan/README.md); direction is locked in
[decision 28](decisions/28-provider-caps-and-captioning-defaults.md):

- [ ] **Pass 1A — Bulk Edit, Settings Reset & Florence-2 detection scope safety** (N16–N19)
- [ ] **Pass 1B — In-place WebP fidelity & Export `.tif`/`.webp`/JPEG fixes** (N4, N6)
- [ ] **Pass 1C — Captioning `contained_path`, `vision_probe`, WD14, `append_tags`, truncation/thinking & `/pipeline` accounting** (1.3, 1.4-path, 1.6, 2.1, 2.3–2.5)
- [ ] **Pass 2A — Honest image sizing (`max_image_px` in Check/Look-for & `1×1` Tagger/Audit, Ollama UI, `LANCZOS`, Target Resolution fixes)** (1.1, 1.5, N1–N3, N5)
- [ ] **Pass 2B — Hard `max_tokens` ceiling, probe/chat timeouts, `Send images` in Captioning & prose-only `strip_underscores`** (1.2, 1.4-switch, 2.2, N10–N14)
- [ ] **Pass 3 — Captioning UI polish, dead `.env` cleanup & minor mismatches** (N7–N9, N15, N20–N22)

### M14 — LoRA Training Iteration Loop (Phase 5)

M13 (Phases 1–4 + UI Placement Passes A & B) is archived in
[m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md). Expand M14 into
PR-level tasks as Phase 5 starts:

- [ ] **Phase 5a — Schema, `TrainerImporter` (`AI-Toolkit` + `GenericFolder`), & CLIP memorization check**
- [ ] **Phase 5b — Analyst training tools (`list_training_runs`, `compare_training_runs`, `view_training_samples`, `get_guide("training")`)**
- [ ] **Phase 5c — `Training` page UI (`+1` under `SHIP & ITERATE`, 7-site routing, sample comparison, preview-first import modal)**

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
| 2026-12-28 | **M13 — UI Placement Pass (Passes A & B)**: Pass A (PR #321: 240px lifecycle sidebar + pinned Utility Dock, TopBar breadcrumbs & plan/GPU pills, Settings toggles, `Runs → Analyst Plans`, `Export` Recent Exports provenance card) and Pass B (Gallery inline Toolbar Set Pill + Popover, removable attribute chips + 1-line `.attr-tag` cards, `ImageDetail` `AttributesPanel` + `/attributes/verify`, Health 3-tab scaling + `stale_attributes` finding, Analyst `ChatStatusStrip`, narrow split-pane thread drawer, & `PlanCard` polish) | [ui-placement-plan.md](analyst-next-plan/ui-placement-plan.md), [m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md) |
| 2026-12-28 | **M13 — Autonomous Analyst & Dataset Attributes (Phases 1–4)**: provider-aware GPU handoff & 2-tier LLM priority, first-class dataset Attributes + calibrated vision batch tagger + pure-NumPy MRV quota solver, durable `dataset_exports` provenance, and Plan-and-Run Auto Mode with Plan Card & visual-audit review UI | [m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md), [decision 27](decisions/27-analyst-plan-and-run.md), [attributes.md](attributes.md), [plan-and-run.md](analyst/plan-and-run.md) |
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
- **Milestones (M1–M13):**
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
  [m12-dataset-analyst-followups.md](roadmap-archive/m12-dataset-analyst-followups.md),
  [m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md).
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
  [handoff-2026-12-27.md](roadmap-archive/handoff-2026-12-27.md),
  [handoff-2026-12-28.md](roadmap-archive/handoff-2026-12-28.md).
