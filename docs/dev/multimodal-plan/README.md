# Multi-Modal Expansion Plan — Image Editing & Video Models

**Status: transient planning specification (2027-01-02; pre-implementation, awaiting user kickoff).**  
**Goal:** Expand Crucible from its current 1:1 static `Image` + caption assumption to support modern image-editing LoRAs (**Track A**, priority) and video / audio-video omni models (**Track B**, later) without splitting into parallel pipelines or breaking existing invariants.

**Companion documents:**
- [track-a-image-editing.md](track-a-image-editing.md) — Implementation-ready technical design for **Phase 0** and **Track A (Phase 1: Image Editing)**.
- [track-b-video.md](track-b-video.md) — Architecture, boundary decisions, and feasibility gate design for **Track B (Phases 2–3: Silent Video & Joint Audio-Video / Omni)**.

---

## 1. Architectural Thesis & Codebase Grounding

Crucible currently models every trainable item as an `Image` row (`backend/models/image.py`) with one active `caption_text` (auto-hashed and GPT-2 token-counted by `_sync_token_count`), while `Video` rows (`backend/models/video.py`) live strictly as raw extraction sources in `{dataset}/videos/`. Four architectural pillars let Crucible absorb image-editing pairs, multi-control setups, and video/omni clips on top of its existing stack:

1. **Soft Workflow Modes on `Dataset`, Never Rigid Locks:** Add a reversible `workflow_mode` lens (`"auto" | "images" | "edit" | "video" | "hybrid"`) and soft `target_profile_id` string on `Dataset` (`backend/models/dataset.py`). Pure-image datasets render identically to today with zero extra UI chrome, while mixed-modality datasets evolve without migrations.
2. **Unified Trainable Target + Ordered Typed Conditioning:** Reuse `Image` (`item_role = "target" | "control"`) in Track A and introduce `Clip` in Track B, joined through one ordered `conditioning_attachments` layer (`slot_index`, `role`, `alignment_mode`). Zero slots = T2I; 1–3 slots = single/multi-control image edits or structural maps; omni slots = video/audio/frame references.
3. **Declarative Target Model Profiles:** Externalize fast-changing spatial multiples, aspect/area bounds, reference token budgets, frame-grid formulas `(fps, step, offset)`, audio rules, and caption schemas into versioned YAML files under `backend/resources/` (`profiles/`) with `{data_dir}/profiles/` user overrides, keeping core routers and UI model-agnostic.
4. **Non-Destructive Authoring, Export-Time Materialization:** Keep master pixels and raw `Video` sources untouched unless explicitly edited in place via `utils.record_in_place`; perform heavy transcoding, CFR FPS resampling, frame snapping, `32 kHz` stereo audio normalization, and structured manifest formatting at export time.

---

## 2. Phased Roadmap Summary

| Phase | Scope | Key Primitives Introduced | Codebase Reuse | Entry Criteria |
| :--- | :--- | :--- | :--- | :--- |
| **Phase 0** | Still-image exports for video LoRAs (1-frame Wan / Hunyuan appearance & style datasets) | Declarative `TargetModelProfile` YAML loader, preflight geometry/token advisories, inspectable starter config templates in `export_service.py` | ~95% (zero schema/migration changes) | Immediate kickoff; verify upstream `ai-toolkit` / `musubi-tuner` 1-frame configs at implementation time |
| **Phase 1 (Track A)** | Image Editing Models (`Qwen-Image-Edit`, `FLUX Kontext` / `FLUX.2`, `Ideogram 4.6 Dev`, `MOSS-Image` Base/SFT + LoRAs) | `Image.item_role`, `conditioning_attachments` table, `image_captions` typed roles, `VersionImageState` mirrors, linked spatial edits, multi-image VLM caption/check, ComfyUI Pair Factory, pair-aware Export & M14 `[Control] -> [Sample]` UI | ~80% (reuses Gallery, Versioning COW, Stats, Health, Analyst, ComfyUI, Training) | Pre-split overloaded files (`backend/services/version_service.py`, `ImageDetailPage.tsx`, `CaptioningPage.tsx`, `SelectionToolbar.tsx`, `ExportPage.tsx`) per `docs/dev/code-architecture.md` |
| **Phase 2 (Track B.1)** | First-Class Silent Video Clips (`Wan 2.2`, `HunyuanVideo 1.5`) | `clips` table + `VersionClipState`, Visual-triage Shot Cutter, CPU optical-flow/cut scoring, multi-frame VLM captioning, video attribute axes + `QuotaSolver`, FFmpeg export transcoding, hybrid image+clip export, M14 synced video playback & temporal drift | ~55% | Pass **Track B Feasibility Gate** (bundled `imageio-ffmpeg` filter/codec audit + `Clip` boundary sign-off) |
| **Phase 3 (Track B.2)** | Joint Audio-Video & Omni Conditioning (`LTX-2.x`, `MiniMax-H3`) | Waveform peak/silence-coverage Health checks, two-stage local ASR + VLM captioning, `32 kHz` stereo export audio normalization, multi-modal `conditioning_attachments` (`FL2VA` / `Ref2VA`), 512-token & guidance-collapse checks | ~45% | Phase 2 stable on real datasets & Windows Portable Zip |

---

## 3. Open Design Questions & Architectural Trade-offs (Handover § 7)

Every open question from Section 7 of the handover is resolved below with concrete options evaluated against `b:\Crucible`.

### 3.1 Q1 — Control Asset Storage Semantics

- **Option A — Separate `control_assets` table + `{dataset}/controls/` directory:** Isolates controls from `images` queries automatically, but duplicates EXIF transposition (`open_rgb` / `_open_safe`), thumbnail generation (`thumbnail_path_for`), quality scoring, crop/resize/LUT/inpaint endpoints, `VersionImageState` COW backups, `licenses.resolve_provenance`, and `contained_path` guards. It also breaks multi-turn edit chains (`A -> B -> C`) where `B` is simultaneously a trainable target and `control_1` for `C`.
- **Option B (Recommended) — Reuse `Image` rows (`item_role = "target" | "control"`) + normalized `conditioning_attachments` table:**
  - Control images live as `Image` rows in the same dataset (files in `{dataset}/images/`, thumbnails via `thumbnail_path_for`), automatically inheriting EXIF handling, `VersionImageState` COW objects, provenance, `contained_path` safety, crop/resize/LUT, and rescanning.
  - `conditioning_attachments` (`target_image_id`, `source_image_id`, `slot_index`, `role`, `alignment_mode`, no `dataset_id`) supports `N:1` multi-control (`control_1..3`), `1:N` shared character/style references, and `A -> B -> C` edit chains seamlessly.
  - **Required safeguards:** Default `ImageFilterParams` (`image_filters.py`) to `item_role="target"` unless requested; count only `"target"` rows in `Dataset.image_count` (`refresh_stats` in `backend/services/dataset_service.py`) while adding `control_count` so `image_count` continues matching export counts; filter `item_role == "target"` inside the existing 6 pinned `_stats_scan` queries so `backend/tests/test_stats_plan.py` stays green; mirror `item_role` and `conditioning_attachments` on `VersionImageState`.

### 3.2 Q2 — Typed Captions Data Model (`description` vs. `edit_instruction` vs. `motion_audio`)

- **Option A — Replace `Image.caption_text` with a child `image_captions` table only:** Eliminates single-column assumptions, but forces rewrites across `ix_images_dataset_caption`, `ix_images_dataset_caption_tokens`, `_sync_token_count` (`backend/models/image.py`), `VersionImageState.caption_text`, `Stats`, `BulkEditPage`, `TagConsolidatePage`, `similar_captions_service.py`, `caption_check.py`, `export_service.py`, and Analyst `captions` privacy filtering.
- **Option B — Store extra roles only in a JSON column on `Image`:** Hard to query, index, or update per role without rewriting JSON blobs (`PM` JSON-mutation trap).
- **Option C (Recommended) — Keep `Image.caption_text` as the materialized active role + add `image_captions` child table + `Image.caption_role`:**
  - `Image.caption_text` (along with `caption_hash`, `caption_token_count`, `caption_style`, `captioned_by`, `captioned_at`, and `caption_match_*`) continues holding the image's **active** caption role (default `"description"`), preserving every existing index, listener, `VersionImageState` diff, `.txt` sidecar, and Analyst query unchanged.
  - A normalized `image_captions` table (`UNIQUE(image_id, role)`, roles `"description" | "edit_instruction" | "motion_audio" | "structured_json"`) stores all non-active and active typed captions, mirrored as nullable `VersionImageState.caption_variants` (`JSON`, no `server_default`, Pass 3b reconcile).
  - Switching a dataset's active role or targeting an explicit `caption_role` in Captioning, Check Captions, Bulk Edit, or Export reads/writes `image_captions` and syncs the active role back into `Image.caption_text` via ORM assignment (firing `_sync_token_count`). `TagConsolidatePage` (`tag_consolidation_service.py`) and `caption_hygiene.has_negations` inspect `caption_role` so imperative edit instructions and structured JSON are neither flattened into tag clusters nor false-flagged as T2I negative phrasing.

### 3.3 Q3 — Target Model Profile Format & Override Layering

- **Option A — Database table + Alembic migrations:** Requires a code release and schema migration for every new 2027/2028 model or bucket-rule tweak.
- **Option B — Hardcoded Python constants:** Couples model quirks directly to application logic and violates trainer-neutrality.
- **Option C (Recommended) — Versioned YAML profiles in `backend/resources/` (`profiles/`) + `{data_dir}/profiles/` user overrides:**
  - `PyYAML>=6.0` is already in both `backend/requirements.txt` and `backend/requirements-ci.txt` (torch-free), and `backend/resources/` already exists and ships inside `scripts/build_portable.py`.
  - A Pydantic schema (`TargetModelProfile`, `schema_version = 1`) validates built-in profiles at load time and merges optional user YAML files from `{data_dir}/profiles/` (with `safe_dataset_path`-style containment inside `profiles/`).
  - `Dataset.target_profile_id` stores a soft string ID (no FK) so deleted/custom user profiles surface a recoverable Health warning rather than crashing DB queries or snapshot restores.

### 3.4 Q4 — External Trainer & Model Contracts (Verification Gate)

Crucible MUST NOT hardcode unverified upstream trainer schemas or guess rapidly changing flags. Before implementing Phase 0, Phase 1, and Phase 2 exporters/importers, verify live upstream contracts at implementation time for:
- **Trainers:** `ai-toolkit` (control folder keys, `cache_latents`, video `num_frames`/`fps`/audio keys, `loss_log.db` & sample naming), `musubi-tuner` (TOML `[[datasets]]`, `metadata.jsonl` keys for image-edit & video, `control_directory`), `diffusion-pipe` (dataset TOML/folder contracts), and KohakuMossTrainer (`control_path_1..3`, `match_target_res`, Base vs. SFT config flags).
- **Target models:** `Qwen-Image-Edit` (32 px bucketing & multi-control slots), `FLUX Kontext` / `FLUX.2` (aspect/res bounds & prompt style), `Ideogram 4.6 Dev` (exact JSON keys `high_level_description` / `style_description` / `compositional_deconstruction`, `<=5` elements, 32 px ref / 16 px out, `20,480` aggregate ref-token formula, license notice wording), `MOSS-Image` (bounding-box layout JSON, slot-shift behavior, weight-tag ban), and `Wan 2.2` / `HunyuanVideo 1.5` / `LTX-2.x` / `MiniMax-H3` (`4n+1` vs `17n+5` grids, `16` vs `24` fps, `FL2VA`/`Ref2VA` caps, `32 kHz` stereo rules).
- **Crucible safeguard:** Ship editable YAML/TOML/JSONL starter templates alongside validated media + `metadata.jsonl` rather than rigid trainer-flag forms.

### 3.5 Q5 — Track B Feasibility Gate: FFmpeg Packaging & `Image` / `Clip` Boundary

1. **FFmpeg Packaging (`manage.ps1`, `manage.sh`, `scripts/build_portable.py`):**
   - **Codebase fact:** `backend/requirements.txt` already bundles `imageio-ffmpeg>=0.6` (providing a static `ffmpeg` binary via `imageio_ffmpeg.get_ffmpeg_exe()`), while `backend/requirements-ci.txt` intentionally omits it (`backend/tests/test_video_probe.py` tests `capabilities: false` branches).
   - **Recommendation:** Keep `imageio-ffmpeg` as the zero-install default (requiring no changes to `scripts/build_portable.py`), add an optional `ffmpeg_path` override in Settings/`.env`, and pipe raw PCM from `ffmpeg` subprocesses into NumPy for waveform peaks & silence detection so `requirements-ci.txt` gains zero audio libraries (`librosa`/`torchaudio`/`pydub`). **Gate:** Before Phase 2 starts, verify on Windows Portable Zip that `imageio-ffmpeg`'s bundled binary supports `fps`, `crop`, `aresample=32000`, `silencedetect`, `aac`, and stream metadata parsing without `ffprobe`.
2. **`Image` vs. `Clip` Data-Model Boundary:**
   - **Option 1 — Fold clips into `images` (`media_kind = "image" | "clip"`):** Bloats `images` (40+ columns, 15 indexes, `STATS_SCAN_INDEX = "ix_images_dataset_id"`), pollutes `test_video_lineage_mirrors.py`, and forces runtime `media_kind != "clip"` guards into crop/resize/LUT/inpaint/detections/`open_rgb`.
   - **Option 2 — Separate `clips` table with zero shared infrastructure:** Duplicates Quota Solver, Attributes, Versioning, Conditioning, and Analyst.
   - **Option 3 (Recommended) — Separate `clips` table + `VersionClipState` + dual-FK `conditioning_attachments` / `media_captions` + shared Python `CuratableItem` adapters:** Keeps `images` and its `_ROWID` / `INDEXED BY` query plans untouched, cleanly isolates range-served clip playback (PM-021), lets `conditioning_attachments` attach `image`, `clip`, `video`, or `audio` targets/sources, and shares `quota_solver.py` (`_load_solver_pool` NumPy matrices), `attribute_service`, `label_service`, `health_service`, and `analyst_tools` via thin adapter protocols.

---

## 4. Crucible Invariants & Verification Matrix (Handover § 6)

| Invariant (`CLAUDE.md` / Handover § 6) | Codebase Mechanism Verified | Track A & B Preservation & CI Guard |
| :--- | :--- | :--- |
| **1. `VersionImageState` mirroring & rebuild paths** | `backend/tests/test_video_lineage_mirrors.py` (`NOT_MIRRORED`, `_DIFF_COLS`, `_DIFF_COMPARE_FIELDS`), `test_labels_survive_rebuild_paths.py`, `test_attributes_survive_rebuild_paths.py`, `test_detections_snapshot.py`, `version_service.py` 4-pass restore | Mirror `item_role` & `caption_role` on `VersionImageState`; add nullable `conditioning_attachments` & `caption_variants` JSON mirrors (Pass 3b reconcile + new AST guards `test_attachments_survive_rebuild_paths` & `test_caption_variants_snapshot`). Cross-dataset `batch_copy_dataset`/`batch_move_dataset` remap links when both sides cross and prune/warn on dangling links; `duplicate_dataset` remaps via `image_id_map`. Track B adds `VersionClipState` with its own mirror guard. |
| **2. In-place pixel edits & path safety** | `utils.record_in_place`, `backend/tests/test_scores_stale.py`, `safe_dataset_path` (403), `contained_path` (job/delete gate), PM-013 stage-flush-swap-commit | Linked spatial edits (`apply_to_linked_controls`) gate every target and `pixel_aligned` control with `contained_path` + `protect_file_before_overwrite` + `commit()`, write temp files, call `record_in_place` on every mutated row, `flush()`, `replace_retrying`, then `commit()`. Refuse or require copy-on-edit when a `pixel_aligned` control is shared by multiple targets. |
| **3. Windows file-locking discipline (PM-021)** | `unlink_retrying`/`rename_retrying`/`replace_retrying` (`FileInUseError` -> `409`), `VideoDetailPage.tsx` `playerReleased` `<video>` unmount, stem-collision guards (`unique_filename_with_thumb`, `unique_poster_path`) | Never mount `<video>` tags on `GalleryPage` grid cards (static poster + hover WebP/sprite only). Unmount `<video>` / `<img>` in `ClipDetailPage`, Shot Cutter, and `ComparePage` before rename/delete/sync. Route all clip/cache mutations through `*_retrying` and add stem-collision guards for hover sprites and waveform caches. |
| **4. Single GPU thread & torch-free CI** | `backend/ml/device.py::run_on_gpu`, `model_manager.lease` (zero `await` after load), `test_gpu_executor_guard.py`, `test_ml_image_opens.py`, `test_video_probe.py` lazy-import AST guard, `requirements-ci.txt` | Keep all VLM/CLIP/SAM/Whisper GPU inference on `run_on_gpu` + `model_manager.lease` + `llm_server.py` handoff. Run FFmpeg probing, optical flow, cut detection, and waveform PCM parsing strictly on CPU threads behind lazy imports (`needs_cv2` / `capabilities()`), keeping `requirements-ci.txt` torch-free and `imageio-ffmpeg`-free. |
| **5. Analyst & provenance safety** | `analyst_context.builder.build_context` privacy categories, `chat_actions` / `PLAN_TIER1_ACTIONS`, `licenses.materialize_by_source`, `export_service._md_inline` / `_md_link` / `_csv_cell` / `safe_external_url` | Expose pair/clip/profile metrics solely via `build_context` & `ToolFilter` privacy partitions; keep automated pair/clip fixes in confirmed `chat_actions` / Plan-and-Run Tier rules. Escape every provenance, caption, and base-model license string interpolated into `CREDITS.md`, `licenses.csv`, `metadata.jsonl`, YAML, or TOML. Use `materialize_by_source` on cross-dataset moves/copies. |
| **6. Stats index pins, router isolation & SLOC caps** | `test_stats_plan.py` (`INDEXED BY ix_images_dataset_id`), `test_image_sort_plan.py` (`_ROWID`), `test_router_import_guard.py`, `scripts/check_code_health.py` | Keep `_stats_scan` single-pass pinned (`WHERE item_role = 'target'` inside existing queries). Keep new business logic in `services/` (zero new router imports). Split overloaded frontend files (`ImageDetailPage.tsx`, `CaptioningPage.tsx`, `SelectionToolbar.tsx`, `ExportPage.tsx`, `ComfyPage.tsx`, `ImageCard.tsx`) or isolate new Track A/B UI into dedicated components/hooks. |
| **7. Avoid trainer config lock-in** | Editable templates + `DatasetExport` / `.crucible-export.json` sidecar | Crucible validates media, slots, geometry, and typed captions against declarative profiles and emits clean folders + `metadata.jsonl` + editable YAML/TOML starter configs without hard-coupling UI forms to volatile trainer CLI flags. |

---

## 5. Ordered Execution Sequence

1. **Phase 0 (PR 0A–0B):** Target Model Profile schema/loader (`backend/resources/` + `profile_service`) + 1-frame still-image video LoRA export templates & preflight advisories in `export_service.py` / `ExportPage.tsx`.
2. **Track A Pre-Splits (PR 1.0):** Behavior-preserving splits for `backend/services/version_service.py` (1859 SLOC, `+3` over ceiling; note `backend/tests/test_version_sources.py` + `test_labels_survive_rebuild_paths.py` path/AST pins), `ImageDetailPage.tsx` (3034 SLOC, `+5` over ceiling), `CaptioningPage.tsx` (1131 SLOC, `+18` over ceiling), and `ExportPage.tsx` / `SelectionToolbar.tsx` seams per `docs/dev/code-architecture.md` before landing Track A.
3. **Track A Core & Conditioning (PR 1.1–1.4):** Schema/Alembic migration (`item_role`, `caption_role`, `conditioning_attachments`, `image_captions`, `VersionImageState` mirrors) + structural guards -> attachment CRUD, cross-dataset & linked spatial editing -> pair-aware `Gallery` / `ImageDetail` / `Compare` inspection -> Edit Health checks & `Analyst` context/tools.
4. **Track A Workflows & Training (PR 1.5–1.8):** Multi-image VLM captioning & pair `caption_check` + Ideogram/MOSS structured formatters -> ComfyUI Synthetic Pair Factory (`forward` & `reverse` modes) -> profile-driven multi-folder Export + `metadata.jsonl` -> M14 `[Control] -> [Sample]` UI & control-preservation curve.
5. **Track B Feasibility Gate & Phases 2–3 (PR 2.0–3.5):** Complete FFmpeg/portable capability audit -> Phase 2 (`Clip` schema + `VersionClipState`, Shot Cutter, CPU temporal scoring/Health, multi-frame VLM captioning, hybrid export, M14 video playback/drift) -> Phase 3 (waveform/silence checks, two-stage ASR+VLM captioning, `32 kHz` stereo normalization, omni conditioning slots).
