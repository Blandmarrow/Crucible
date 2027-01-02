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

## Next session (updated 2027-01-02)

1. **Multi-modal expansion kickoff (Phase 0 -> Track A Image Editing):** Codebase-grounded roadmap & implementation plan drafted in [multimodal-plan/README.md](multimodal-plan/README.md) ([Track A spec](multimodal-plan/track-a-image-editing.md), [Track B feasibility](multimodal-plan/track-b-video.md)); confirm kickoff with the user before starting Phase 0 (still-image video LoRA exports) and Track A pre-splits (`PR 1.0`).
2. **Shipped baseline:** `v1.12.0` (PRs #345–#346) and `v1.11.0` (M14.1, PRs #332–#344, archived in [m14-1-training-telemetry.md](roadmap-archive/m14-1-training-telemetry.md)) are live on `main`.

Earlier handoffs: [roadmap-archive/handoff-2027-01-01.md](roadmap-archive/handoff-2027-01-01.md),
[roadmap-archive/handoff-2026-12-31.md](roadmap-archive/handoff-2026-12-31.md),
[roadmap-archive/handoff-2026-12-30.md](roadmap-archive/handoff-2026-12-30.md),
[roadmap-archive/handoff-2026-12-28.md](roadmap-archive/handoff-2026-12-28.md),
[roadmap-archive/pre-m14-settings-pipeline-hardening.md](roadmap-archive/pre-m14-settings-pipeline-hardening.md).

## Now

### Active milestones

- **Multi-Modal Expansion (planned, awaiting kickoff):** Sequenced in [multimodal-plan/README.md](multimodal-plan/README.md) — **Phase 0** (still-image exports for video LoRAs) → **Track A / Phase 1** (Image Editing Models: `conditioning_attachments`, typed captions, Target Model Profiles, pair-aware Captioning/ComfyUI/Export/M14) → **Track B / Phases 2–3** (Video & Audio-Video Models after FFmpeg + `Clip` feasibility gate).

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
| 2027-01-02 | **Streaming CLIP memorization check (`feat/clip-memorization-streaming`)**: chunked streaming corpus scan (`CORPUS_STREAM_CHUNK = 4096`, `StreamingMemorizationAccumulator`, single-pass float64 corpus centroid, deterministic min-ID tie-breaking, index-pinned live scan with no `TEMP B-TREE`, PM-008 `done=0, total=0` compare progress), torch-free scale benchmark (`backend/scripts/bench_memorization.py`), "potential memorization" warning-sign wording across UI and docs, and `docs/training-inspection.md` split into `docs/training-samples-clip.md` | [storage.md](training/storage.md), [ui.md](training/ui.md), [training.md](training.md) |
| 2027-01-01 | **v1.12.0** (PRs #345–#346): Dataset Docs & Shared Library (**Docs** tab in Notes rail, upload/drop/paste `.md`/`.txt`/`.pdf`/`.yaml`/`.json`/`.csv`/`.toml`, Shared Library live-linking, on-demand Analyst `search_attachments` / `read_attachment` tools) and Caption Hygiene & Verify Loop (Write-mode *Answered "no"* scope + **Health** **Fix** handoff, built-in **Verify & Prune** preset chip, prose **Negative phrasing** flag with one-time backfill) | [notes.md](analyst/notes.md), [jobs.md](captioning/jobs.md), [health.md](analyst/health.md), [captioning.md](captioning.md) |
| 2027-01-01 | **Note attachments & shared document library (PR #346, `feat/note-attachments`)**: dataset-private and shared-library reference docs (Markdown, text, PDF, YAML, JSON, CSV, TOML, up to 25 MB; `note_attachments` / `dataset_library_attachments`, migration `d7f3b9a1e6c2`), Analyst `search_attachments` / `read_attachment` tools offered only when a dataset has attachments, shared doc engine (`doc_text.py`, `doc_text_search.py`) extracted from `user_docs_service.py`, and a **Docs** tab in the notes rail with upload, drag-and-drop and the Shared Library dialog | [notes.md](analyst/notes.md), [tool-summary-table.md](analyst/tool-summary-table.md), [ui.md](analyst/ui.md) |
| 2027-01-01 | **Caption verification loop, Verify & Prune preset & negation hygiene (PR #345, `feat/caption-hygiene-and-verify-loop`)**: Write-mode `Answered "no"` scope (`caption_match="no"` across single-pass `/preview`, `/run`, `/pipeline`), non-leaking built-in **Verify & Prune** audit preset (`VERIFY_PRUNE_PROMPT`, send-time `effectiveStepTemperature` `0`), fast widened prose-only `has_negations` flag (`backend/services/caption_hygiene.py`, live sync across all write/restore/duplicate paths + `images`/`version_image_states` Alembic backfill `c2e8a5d1f4b9`), `caption_negations` Health finding + split-view mode/scope handoff (`caption_mismatch` → *Answered "no"*), Image Detail flag badges, and `captioning.py` / `jobs.md` splits | [jobs.md](captioning/jobs.md), [execution.md](captioning/execution.md), [health.md](analyst/health.md), [captioning.md](captioning.md) |
| 2027-01-01 | **v1.11.0** (PRs #332–#344): M14 LoRA Training Iteration Loop & M14.1 Training Telemetry/UI/Chart Zoom (**Training** page, AI-Toolkit/Generic/Notes-Only import, Sync & Auto-sync, Loss & `CLIP Trajectory` charts with zoom/pan/Expand, **What Changed (A → B)**, checkpoint verdicts & `★ Best: @step`, CLIP memorization check + dual LAION/V2.5 scoring + **Hot Culprits**, Analyst training tools), automated first-use model capability probes + **Check all**, Windows launcher icon/taskbar identity/dark title bar, and pre-release fixes (small context windows, Gallery scroll restore, API-key probe reset, version cleanup refresh, modal backdrop drag) | [m14-lora-training-loop.md](roadmap-archive/m14-lora-training-loop.md), [m14-1-training-telemetry.md](roadmap-archive/m14-1-training-telemetry.md), [training.md](training.md), [llm-providers.md](llm-providers.md) |
| 2027-01-01 | **Training chart zoom, pan & expand dialog (PR #344, `feat/training-chart-zoom-expand`)**: horizontal drag-to-zoom, `Shift`/middle-drag pan, delta-scaled wheel zoom, viewport-responsive expand dialog (`ChartExpandModal`, scrollable in short windows, live Auto-sync while open, closes on dataset switch), 1–2–5 round ticks & step-aware formatting, zoomed Y-axis auto-refit (EMA curves, sparse `val_loss`, CLIP edge crossings), touch hover preservation, `useModalBehavior` backdrop press-origin guard, and chart pre-splits (`useTrainingChartState`, `LossCurveAxes`, `trainingTrajectoryPlotData`) | [training.md](training.md), [ui.md](training/ui.md) |
| 2027-01-01 | **M14.1 — Training Telemetry, Analytics & UI Pass (Batches 0–3, PRs #340–#343)**: SLOC pre-splits, A→B diff strip, clickable chart dots, EMA (`0.85`) / spike clip / LR / X-axis controls, Hot Culprits strip & Hold-Space peek/culprit split, checkpoint verdicts (`a4d7e2b9c5f1`) & `★ Best: @step`, `wall_time` pace/progress/ETA, uniform bucket `loss_std` + `±σ band`, widened 16-key metrics + Right Y-axis (`LR (scaled)`), opt-in 60s Auto-sync, two-pass immutable Sync `metrics_json` merge/invalidation, pure-NumPy CLIP & mode-collapse (`clip_inter_prompt_sim`) trajectories, CPU LAION + opt-in GPU Aesthetic V2.5 scoring with scorer-matched baseline guard, `CLIP Trajectory` chart tab, and Analyst verdicts/pace/trajectories/Hot Culprits with 256-combo privacy matrix | [m14-1-training-telemetry.md](roadmap-archive/m14-1-training-telemetry.md), [training.md](training.md) |
| 2026-12-31 | **Automated model capability probes (`feat/auto-model-probes`)**: `model_probes.py` orchestrator with waiter-counted coalescing/cancellation, one-click **Check all** (`POST /providers/{id}/probe-all`, `ProviderCapabilities`), check-on-first-use at Step 0 for vision jobs (`caption_check`, `look_for`, `attribute_tag`, `visual_audit`) and turn start for Analyst Chat (with in-memory hold-off on inconclusive 502s), `probe_seq` live cache refresh, and per-option confirmed card pinning (`option_pins`) | [llm-providers.md](llm-providers.md), [sending.md](analyst/sending.md), [images.md](analyst/images.md), [attributes.md](attributes.md) |
| 2026-12-31 | **M14 — LoRA Training Iteration Loop (Pre-M14 code splits + Phases 5a–5c)**: SQLite training run/checkpoint/sample schema, read-only AI-Toolkit & GenericFolder importers, native `loss_log.db` & CSV loss parsing, `.crucible-export.json` auto-linking, idempotent Sync/Refresh, CLIP nearest-neighbor memorization check, Analyst training tools (`list_training_runs`, `compare_training_runs`, `view_training_samples`, `get_guide("training")`), and `Training` page UI (`+1` under Ship & Iterate, 7-site routing, preview-first import, SVG loss curves, sample comparison, user guide & E2E) | [m14-lora-training-loop.md](roadmap-archive/m14-lora-training-loop.md), [training.md](training.md), [panes-routing.md](panes-routing.md) |
| 2026-12-30 | **Code architecture guardrails (v1.1)** ([decision 29](decisions/29-code-architecture.md)): SLOC role caps & `+25` hotfix buffer, 83-file monotonic baseline (`scripts/code-health-baseline.json`), CI `--fail-on-shrink` + `--check-baseline-diff`, 3 `IMPORT_RULES` (+ `test_router_import_guard.py`), 9 subpackage-safe backend guard tests, and seeded pre-M14 split queue | [code-architecture.md](code-architecture.md), [decision 29](decisions/29-code-architecture.md) |
| 2026-12-30 | **v1.10.0** (PRs #330–#331): in-app Documentation browser (`DocViewerModal`, TopBar book button, `? Guide` → **Read full documentation**) & Analyst `search_docs`/`read_doc` tools with clickable guide chips, plus v1.9.0 review fixes (Quota Solver `NumberField` + next unused pair + duplicate guard, faster solver/axis updates, export version dirty-check parity, sidebar/TopBar polish) | [tool-catalog.md](analyst/tool-catalog.md), [chat-ui.md](analyst/chat-ui.md), [export.md](export.md) |
| 2026-12-30 | **v1.9.0 review fixes** (PR #331): quota solver form (`NumberField` inputs, next unused axis/value pair, duplicate guard), sidebar arrow keys reach the dataset, version and Automate buttons, inert TopBar bell removed, export dirty check covers labels, attributes, detections and scores, unknown-dataset 404s on tag runs, less allocation in `quota_solver.py`; structural refactors F-09/F-10 deferred | [export.md](export.md), [keyboard.md](keyboard.md), [attributes.md](attributes.md) |
| 2026-12-29 | **Analyst user-documentation lookup & in-app guide viewer** (PR #330): `search_docs` and `read_doc` tools over `docs/*.md` (always enabled with `needs=frozenset()`, offset-based paging, readable `intro` section, stopword/plural search, short `DOCS_TOOLS_PROMPT` when all dataset toggles are off), `GET /api/v1/docs` routes, clickable `[[doc:slug#section]]` chips & relative `.md` links opening `DocViewerModal` | [tool-catalog.md](analyst/tool-catalog.md), [tool-registry.md](analyst/tool-registry.md), [chat-ui.md](analyst/chat-ui.md) |
| 2026-12-29 | **v1.9.0** (PRs #311–#329): M13 Autonomous Analyst & Dataset Attributes (GPU handoff, structured attributes, calibrated batch tagger, multi-axis quota solver, Plan-and-Run Auto Mode & lossless PNG visual audit, durable export provenance & `.crucible-export.json`), UI Placement Passes A & B (lifecycle sidebar, TopBar pills, Health 3-tab layout, `Runs → Analyst Plans`, `Recent exports`), Pre-M14 Settings & Pipeline Hardening (Decision 28), 28% smaller Analyst prompts, and full 20-page `? Guide` coverage | [m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md), [pre-m14-settings-pipeline-hardening.md](roadmap-archive/pre-m14-settings-pipeline-hardening.md), [decision 27](decisions/27-analyst-plan-and-run.md), [decision 28](decisions/28-provider-caps-and-captioning-defaults.md) |
| 2026-12-29 | **Pre-M14 — Settings & Pipeline Hardening (Passes 1–3)**: resolved all 11 verified handover issues and 22 newly audited findings across Settings/Bulk Edit/Detection scope safety, lossless/high-quality WebP & Export TIFF/JPEG/quality fixes, Captioning `contained_path`/`Send images`/`vision_probe`/truncation/thinking/`/pipeline` accounting, Decision 28 honest `max_image_px` & hard `max_tokens` ceilings, Ollama DB settings, probe/chat timeout scaling, Visual Audit lossless PNG default + JPEG toggle, LaMa 768 px OOM warning, and UI/config cleanup | [pre-m14-settings-pipeline-hardening.md](roadmap-archive/pre-m14-settings-pipeline-hardening.md), [decision 28](decisions/28-provider-caps-and-captioning-defaults.md) |
| 2026-12-28 | **M13 — UI Placement Pass (Passes A & B)**: Pass A (PR #321: 240px lifecycle sidebar + pinned Utility Dock, TopBar breadcrumbs & plan/GPU pills, Settings toggles, `Runs → Analyst Plans`, `Export` Recent Exports provenance card) and Pass B (Gallery inline Toolbar Set Pill + Popover, removable attribute chips + 1-line `.attr-tag` cards, `ImageDetail` `AttributesPanel` + `/attributes/verify`, Health 3-tab scaling + `stale_attributes` finding, Analyst `ChatStatusStrip`, narrow split-pane thread drawer, & `PlanCard` polish) | [ui-placement-plan.md](analyst-next-plan/ui-placement-plan.md), [m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md) |
| 2026-12-28 | **M13 — Autonomous Analyst & Dataset Attributes (Phases 1–4)**: provider-aware GPU handoff & 2-tier LLM priority, first-class dataset Attributes + calibrated vision batch tagger + pure-NumPy MRV quota solver, durable `dataset_exports` provenance, and Plan-and-Run Auto Mode with Plan Card & visual-audit review UI | [m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md), [decision 27](decisions/27-analyst-plan-and-run.md), [attributes.md](attributes.md), [plan-and-run.md](analyst/plan-and-run.md) |
| 2026-12-26 | **Analyst prompt diet & on-demand guides** (PR #311): fixed prompt and tool schemas cut 28% (~10,200 to ~7,300 tokens per turn); `get_guide(topic)` serves the `recaption` and `content_groups` block syntax on demand | [tool-registry.md](analyst/tool-registry.md), [trial-runs.md](analyst/trial-runs.md#prompt-diet-and-on-demand-get_guide-sweep-2026-12-26) |
| 2026-12-26 | **v1.8.0** (PRs #291–#310): Decision 25 Analyst loop, image sets, near-duplicates, `make_set`, recaption, move-to-folder, ordered browsing, filtered breakdowns, tool-loop limits, re-flagging from stored scores, threshold suggestions; Gallery **Back to my filters** & current-filename search; faster custom content groups; per-model `image_tokens` measurement; M5 legacy import retirement | [decision 25](decisions/25-analyst-tool-limits-and-near-duplicates.md), [decision-25-analyst-loop.md](roadmap-archive/decision-25-analyst-loop.md) |
| 2026-12-26 | **Per-model `image_tokens` measurement** (`feat/measure-image-tokens`): Check vision measures tokens at `max_image_px` (up to 4096 px) with Round 2+ real `tokens_in` safety net | `docs/dev/analyst/images.md`, `docs/dev/analyst/images-chat.md` |
| 2026-12-22–25 | **Decision 25 — Analyst loop, image sets & wider actions** (19 steps, PRs #291–#307): reliable wrap-up, configurable limits, `ChatImageSet`, CPU CLIP `find_near_duplicates`, `make_set`, ordered browsing, `reflag_service.py` | [decision 25](decisions/25-analyst-tool-limits-and-near-duplicates.md), [decision-25-analyst-loop.md](roadmap-archive/decision-25-analyst-loop.md) |
| 2026-12-22 | **v1.7.2** (PRs #289–#290): master-detail Custom content groups editor + Independent mode; Analyst `search_visual`, content-group patch actions with Undo, CPU CLIP text queries; Launcher update check | [decision 22](decisions/22-user-chosen-content-groups.md), [decision 24](decisions/24-analyst-custom-content-groups.md) |
| 2026-12-21 | **v1.7.1**: relocatable installs, in-place `venv` repair, startup dataset-path relocation, pre-migration DB backups, single-instance Windows launcher guard | — |
| 2026-12-20 | **v1.7.0** (PRs #275–#288): Windows Portable Zip & WPF launcher, custom content groups, keyboard shortcuts, Analyst 44-filter expansion, `? Guide` onboarding, scale pass 2 | — |

### Archive index (October 2026 to January 2027)

- **Consolidated pre-v1.7.0 summary:**
  [landed-2026-10-to-12.md](roadmap-archive/landed-2026-10-to-12.md).
- **Milestones (M1–M14.1):**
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
  [m13-autonomous-analyst.md](roadmap-archive/m13-autonomous-analyst.md),
  [pre-m14-settings-pipeline-hardening.md](roadmap-archive/pre-m14-settings-pipeline-hardening.md),
  [m14-lora-training-loop.md](roadmap-archive/m14-lora-training-loop.md),
  [m14-1-training-telemetry.md](roadmap-archive/m14-1-training-telemetry.md).
- **Executed doc splits:**
  [splits-executed.md](roadmap-archive/splits-executed.md),
  [splits-executed-2026-12.md](roadmap-archive/splits-executed-2026-12.md),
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
  [handoff-2026-12-28.md](roadmap-archive/handoff-2026-12-28.md),
  [handoff-2026-12-30.md](roadmap-archive/handoff-2026-12-30.md),
  [handoff-2026-12-31.md](roadmap-archive/handoff-2026-12-31.md),
  [handoff-2027-01-01.md](roadmap-archive/handoff-2027-01-01.md).
