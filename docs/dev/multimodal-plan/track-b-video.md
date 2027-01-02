# Track B Architecture & Feasibility Design — Video & Audio-Video Models

**Status: transient planning specification (2027-01-02; architecture & feasibility design).**  
**Scope:** Phase 2 (First-Class Silent Video Clips: `Wan 2.2`, `HunyuanVideo 1.5`) and Phase 3 (Joint Audio-Video & Omni Conditioning: `LTX-2.x`, `MiniMax-H3`).

---

## 1. Pre-Phase 2 Feasibility Gate (Must Clear Before Implementation)

Do not begin Phase 2 implementation until these two gates are verified and signed off:

1. **FFmpeg Packaging & Capability Matrix (`imageio-ffmpeg` vs. System Binary):**
   - **Verified today:** `backend/requirements.txt` installs `imageio-ffmpeg>=0.6` (bundled static `ffmpeg` binary, shipped via `manage.ps1` / `manage.sh` and `scripts/build_portable.py`), while `backend/requirements-ci.txt` intentionally excludes it (`backend/tests/test_video_probe.py` enforces lazy imports, while `backend/tests/test_video_extract.py` and `backend/tests/test_video_extract_http.py` test `capabilities: false` branches).
   - **Gate check:** Verify on both Windows Portable Zip and Linux that `imageio_ffmpeg.get_ffmpeg_exe()` supports `fps` CFR resampling, `crop`, `aresample=32000`, `silencedetect`, `pcm_s16le` pipe output, `aac` audio encoding, and stream/FPS/VFR metadata extraction (`ffmpeg -i` stderr parse or optional `ffprobe` if `shutil.which("ffprobe")` is available). Add an optional `ffmpeg_path` override in Settings / `.env`.
   - **Zero new Python audio libs in CI:** Extract waveform peaks (`s16le` mono PCM via subprocess stdout) and silence spans purely in NumPy (`backend/services/`), keeping `pydub`, `librosa`, and `torchaudio` out of `backend/requirements-ci.txt`.
2. **`Image` vs. `Clip` Data-Model Boundary:**
   - Keep `images` (`backend/models/image.py`) strictly for still images and `videos` (`backend/models/video.py`) strictly for raw source footage in `{dataset}/videos/`.
   - Introduce a dedicated `clips` table + `VersionClipState` mirror rather than folding clips into `images`, preserving `ix_images_dataset_id` / `_ROWID` query plans (`backend/tests/test_stats_plan.py`, `backend/tests/test_image_sort_plan.py`) and `backend/tests/test_video_lineage_mirrors.py`.
   - Unify cross-cutting subsystems via dual nullable FKs (`image_id`, `clip_id` with SQLite `CHECK ((image_id IS NOT NULL) != (clip_id IS NOT NULL))` and partial unique indexes) on `conditioning_attachments` and `media_captions`, plus thin Python `CuratableItem` adapters feeding `quota_solver.py`, `health_service.py`, `attribute_service.py`, and `analyst_tools/`.

---

## 2. Phase 2 Architecture — First-Class Video Clips (Silent T2V / I2V)

### 2.1 `Clip` Entity & Proxy Storage Layout
- **ORM table `clips` (new model module in `backend/models/`):**
  - Identity & source lineage: `id` (UUID 36), `dataset_id` (`FK datasets.id CASCADE`), `source_video_id` (`FK videos.id SET NULL`, indexed), `filename` / `slug`, `subfolder` (virtual, matching `Image.subfolder`).
  - Non-destructive edit bounds: `in_ms: int`, `out_ms: int`, `crop_rect: JSON | None` (`{x, y, w, h}` even-snapped), `fps_override: float | None`, `target_num_frames: int | None`, `keep_audio: bool = False`.
  - Probed / scored specs: `source_fps`, `is_vfr: bool`, `width`, `height`, `has_audio: bool`, `audio_channels: int | None`, `audio_sample_rate: int | None`, `motion_score: float | None`, `has_internal_cut: bool | None`, `scores_stale: bool`, `aesthetic_score`, `blur_score`, `nsfw_score`, `watermark_score`, `clip_embedding` (`deferred=True`), `pixel_tag` (rotated on trim/crop change so `clip_attributes` detect staleness).
  - Role & caption: `item_role` (`"target" | "control"`), `caption_text` (default `caption_role = "motion_audio"`).
  - Lightweight proxy paths: `poster_path`, `hover_sprite_path`, `waveform_peaks_path` — stored under `{dataset}/clips/cache/` with strict `contained_path` + stem-collision guards (`unique_poster_path` pattern from PM-007).
- **Versioning:** `VersionClipState` mirrors `Clip` columns + `label_ids`, `attributes`, `conditioning_attachments`, and `caption_variants`, guarded by its own structural mirror test. `Video` remains unversioned source media (matching `CLAUDE.md`).

### 2.2 Visual-Triage Shot Cutter & `Gallery` Placement
- **Raw `Video` → `Clip` creation:** Extend `VideoStrip.tsx` / `VideoDetailPage.tsx` (`TrimBar.tsx`, `CropOverlay.tsx`) into a Shot Cutter workspace:
  - **CLIP visual triage:** Before cutting a 30-minute raw video, sample keyframes (`video_service.py` on CPU decode, CLIP embeddings via `device.run_on_gpu`) so users filter/jump directly to relevant shots.
  - **Formula-driven grid snapping:** Snap `[in_ms, out_ms]` to the active `TargetModelProfile` frame formula (`step * n + offset` at target FPS — e.g. `4n + 1` at `16`/`24` fps for Wan/Hunyuan, `17n + 5` at `24` fps for MiniMax-H3) and offer a **"Clean Start Frame" nudge** (`sharpness` / `is_degenerate` from `backend/services/video_frames.py`) for I2V / FramePack first-frame anchoring.
  - **Single-shot cut invariant:** Run `scenedetect` / luma cut check inside `[in_ms, out_ms]` to flag unintended internal cuts.
- **Unified `Gallery` (`GalleryPage.tsx`):**
  - When clips exist (`video_clip_count > 0`) or `workflow_mode in ("video", "hybrid")`, extend `TypeFocusBar` (`All | Images | Pairs | Clips`) with clip filter chips (`fps`, `motion_score`, `has_audio`, `frame_grid_fit`).
  - **PM-021 Strict Grid Rule:** Clip cards in `GalleryGrid.tsx` **never mount `<video>` tags** — render static `poster_path` `<img>` + optional hover animated WebP/sprite + compact spec pills (`73f · 24fps`, motion score, audio icon).
  - **`ClipDetailPage` (new lazy page):** Hosts the **single** mounted `<video>` player with `in_ms`/`out_ms` loop playback, waveform scrubber, frame-step arrows, and `playerReleased` unmount-before-mutate discipline (identical to `VideoDetailPage.tsx`).

### 2.3 CPU Temporal Scoring, Multi-Frame VLM Captioning & Export
- **Temporal Health & Scoring (`backend/tests/test_gpu_executor_guard.py` compliant):**
  - **CPU worker thread:** VFR detection, FPS mismatch vs. active `TargetModelProfile`, duration shorter than minimum `num_frames`, internal jump-cut/dissolve detector, and optical-flow motion magnitude (`cv2` inside lazy-import function behind `needs_cv2` gate).
  - **GPU single thread (`run_on_gpu`):** Sample 3–5 evenly spaced frames per clip in memory (`open_rgb`-normalized) through existing `aesthetic_scorer`, `technical_scorer`, `watermark`, `nsfw_scorer`, and `clip` (mean-pooled clip vector for `QuotaSolver` & near-duplicate detection).
- **Multi-frame VLM Captioning (`motion_audio`) & Video Attributes:**
  - Reuse `backend/services/vision_batching.py` strip/multi-part encoding (`build_contact_sheet` / `encode_multi_part_urls` ordered `T0..T4`) with choreography templates (framing, subject motion, camera motion, lighting transitions).
  - Seed default video `AttributeAxis` templates (`camera_motion`, `motion_intensity`, `shot_length`, `audio_type`) feeding existing `quota_solver.py` and `HealthPage.tsx`.
- **Export-Time FFmpeg Materialization & Hybrid Profiles:**
  - `export_service.py` invokes `ffmpeg` on CPU worker threads to execute `[in_ms, out_ms]` trim, `crop_rect`, CFR FPS resampling (fixing baked-in slow-motion from 30 fps footage on 16/24 fps models), and frame-count truncation/snapping, writing atomic temp files then `replace_retrying`.
  - Support **hybrid multi-block exports** (still `Image` rows + `Clip` rows in one `DatasetExport`, emitting starter multi-block TOML/YAML templates for `ai-toolkit`, `musubi-tuner`, and `diffusion-pipe` — all external trainer keys flagged for implementation-time verification).
- **M14 `TrainingPage` Video Support:**
  - Extend `AIToolkitImporter` / `GenericFolderImporter` to ingest `.mp4`/`.webm` samples into `TrainingSample`, generate poster + hover WebP previews (zero `<video>` in grid cards!), mount synced A/B `<video>` players inside `SampleZoomModal`, and compute frame `0 -> mid -> end` CLIP/identity cosine drift scores (`clip_temporal_drift`) on `TrainingCheckpoint.metrics_json`.

---

## 3. Phase 3 Architecture — Joint Audio-Video & Omni Conditioning

Phase 3 extends Phase 2 primitives for joint audio-video and multi-modal reference models (`LTX-2.x`, `MiniMax-H3`):

1. **Waveform Trimming & Audio Health Checks:**
   - Extract cached waveform peaks JSON/PNG (`{dataset}/clips/cache/`) via `ffmpeg` PCM pipe on CPU threads.
   - Compute RMS / `silencedetect` coverage per clip: `health_service.py` flags missing audio, mono-only streams, sample rate mismatch, and silent spans when the active `TargetModelProfile` mandates full-duration non-silent audio (e.g., MiniMax-H3).
2. **Two-Stage Audio + Vision Captioning:**
   - Stage 1 (Audio): Run lightweight local ASR (e.g., Whisper on `device.run_on_gpu` under `model_manager.lease` + `llm_server.prepare_gpu_for_pytorch`) plus audio-event tags over the clip's `[in_ms, out_ms]` span, caching transcript/SFX metadata on `Clip`.
   - Stage 2 (Vision): Inject transcript + SFX cues into the multi-frame VLM prompt so `motion_audio` captions stay grounded without requiring native audio+video VLM support.
   - Enforce active profile token-cap warnings (e.g., `512`-token cap in `ai-toolkit` for MiniMax-H3) via `utils.count_caption_tokens` / tokenizer checks.
3. **Export-Time `32 kHz` Stereo Normalization:**
   - `ffmpeg` export pipeline resamples/upmixes/normalizes audio (`-ar 32000 -ac 2`) according to profile `audio` spec (`optional | required_stereo_32k`) and fails preflight on silent clips when required.
4. **Omni Conditioning Slots (`FL2VA` & `Ref2VA`):**
   - Extend `conditioning_attachments` (`source_kind: "image" | "clip" | "video" | "audio"`) with profile-enforced per-modality caps (e.g., MiniMax-H3 `FL2VA` 0–2 first/last anchor frames; `Ref2VA` up to 9 images, 3 videos, 3 audio refs, max 12 mixed assets), reusing the exact ordered slot UI and Health slot-validation framework built in Track A.
5. **Guidance-Distilled Collapse Monitoring (M14):**
   - Track frame-to-frame luminance/CLIP collapse (`clip_temporal_drift`, intra-clip sharpness drop) across training steps in `TrainingPage.tsx` so long guidance-distilled runs surface early degradation warnings.

---

## 4. Track B Key Risks & Mitigations

| Risk | Impact | Mitigation |
| :--- | :--- | :--- |
| **VFR / non-seekable source footage desyncs trim handles** | Exported clips drift out of frame-grid alignment or include jump cuts | Flag VFR in `Clip` probe (`health_service.py`); preview trims via PTS-accurate seek and materialize CFR via `ffmpeg -vf fps=...` at export time |
| **Windows `ERROR_SHARING_VIOLATION` (PM-021) on clip/proxy files** | 500s or partial deletes on Windows when `<video>` holds range requests open | Zero `<video>` tags on `GalleryGrid`; unmount player in `ClipDetailPage` & `SampleZoomModal` before delete/re-encode; mutate via `*_retrying` |
| **CI breakage from heavy video/audio deps** | `backend-tests` and `migration-drift` fail in torch-free / ffmpeg-free CI | Keep `clips` / `profiles` / `export` pure-Python + lazy imports behind `needs_cv2` / `capabilities()` guards (matching `test_video_probe.py`) |
| **Trainer schema churn (`ai-toolkit`, `musubi-tuner`, `diffusion-pipe`)** | Exported configs break after upstream trainer updates | Keep Crucible's output focused on validated media + `metadata.jsonl` + editable starter templates; verify upstream contracts at Phase 2 kickoff |
