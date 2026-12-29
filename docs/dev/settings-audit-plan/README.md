# Settings & Pipeline Hardening Plan (Pre-M14)

**Status: transient (Planned — 2026-12-29; direction approved by the user in
[decision 28](../decisions/28-provider-caps-and-captioning-defaults.md)).**
Its place in the active order is ahead of **M14** in [roadmap.md](../roadmap.md#now).
As each pass lands, move durable subsystem rules into the relevant topic files under
`docs/dev/` and update end-user docs under `docs/`; delete this folder once all three
passes ship.

## Context & audit summary

A read-only audit on 2026-12-29 verified all **11 claims** from an earlier handover review
against the live tree and swept the rest of Crucible for similar silent caps, ignored
settings, and UI-to-backend mismatches.

- **Handover claims (1.1–1.6, 2.1–2.5):** **10 fully confirmed** and **1 partially true**
  (**2.1**: `/captioning/run` omits `is_wd14`; `CaptioningPage.tsx` works around it by
  coercing `style: "tags"`, while `ImageDetailPage.tsx` and direct API callers still hit
  it). None were already fixed.
- **New oversights discovered and verified (N1–N22):** 22 additional issues across vision
  batching, visual audit, Ollama, in-place WebP edits, Export, ComfyUI prompt generation,
  probes/chat timeouts, Settings, Bulk Edit, and Captioning UI.
- **Verified clean (do not re-audit unnecessarily):** `OpenAIProvider` ORM/schema/`from_orm_row`
  propagation and probe resets; video frame extraction JPEG quality & bounds; `provider_sends_images`,
  `contained_path`, and `vision_verdict` gates on `analyst_images`, `attribute_tagger`,
  `visual_audit_service`, `vision_probe`, and `logprobs_probe`; zero hardcoded
  `detail: "low"` vision payloads; DB `ThresholdSettings` wiring in `routers/detection.py`
  and `routers/quality.py`; and fixed architectural ML input sizes (CLIP 224, SigLIP 384,
  DINOv2 224, Marqo NSFW 384, WD14 448).

## Approved design rulings (Decision 28)

Locked in by the user on 2026-12-29 — full record in
[decision 28](../decisions/28-provider-caps-and-captioning-defaults.md) (amends
[decision 21](../decisions/21-dataset-analyst.md)):

1. **Image size caps:** `Check captions`, `Look for…`, and `1×1` mode / `1×1` fallback of
   Attribute Tagger and Visual Audit follow `provider.max_image_px` directly. Multi-image
   modes (`4×1`, `2×2`, `3×3`) keep sensible per-cell/sheet defaults clamped by
   `max_image_px`, clearly show exact sent pixels in the UI, and allow overriding. Ollama
   exposes `ollama_image_max_px` and timeout in Settings. `encode_data_url()` switches to
   `Image.Resampling.LANCZOS`, and `ResolutionPicker` warns when Target Resolution exceeds
   `max_image_px` or Ollama's cap.
2. **Hard `max_tokens` ceiling:** No feature or retry may request more tokens than
   `provider.max_tokens`. Short structured tasks may start small for speed, with retries
   clamped to `provider.max_tokens`. Remove the upward `max(max_tokens, 8192)` floor in
   `backend/ml/prompt_generator.py`.
3. **`Send images` applies to Captioning:** Both `/captioning/run` and
   `/captioning/pipeline` enforce `provider_sends_images(row)` alongside
   `contained_path(..., settings.datasets_dir)`.
4. **Prose-only `strip_underscores`:** Restrict `_normalize_underscores` to prose styles
   only, matching the UI label and `docs/captioning.md`.

---

## Findings inventory

### Handover items (1.1–2.5)

| ID | Summary | Primary files | Target slice |
|---|---|---|---|
| **1.1** | `Check captions` & `Look for…` clamp images to `768 px` (`MEASURED_SIDE`); `is_measured()` checks `side == 768`; Settings promises "no upper limit" | `backend/services/caption_check.py`, `backend/services/look_for_service.py`, `frontend/src/pages/SettingsPage.tsx`, `frontend/src/components/captioning/CheckCaptionsMode.tsx`, `frontend/src/components/gallery/LookForDialog.tsx` | Pass 2A |
| **1.2** | `Check captions`, `Look for…`, and `logprobs_probe` ignore `cfg.max_tokens` (`8`/`4096`, `4×` retry up to `16384`) | `backend/ml/yes_no_logprobs.py`, `backend/services/yes_no_image.py`, `backend/services/logprobs_probe.py` | Pass 2B |
| **1.3** | `LookForRun.config` written once in `start_run()`, goes stale on "Run the rest" or when model thinks | `backend/services/look_for_service.py` | Pass 1C |
| **1.4** | Captioning `/run` & `/pipeline` skip both `contained_path` (security gap) and `provider_sends_images` | `backend/routers/captioning.py`, `backend/services/caption_setup.py`, `frontend/src/pages/SettingsPage.tsx` | Pass 1C (`contained_path`), Pass 2B (`Send images`) |
| **1.5** | `encode_data_url()` uses Pillow default `BICUBIC` instead of `LANCZOS`; `ResolutionPicker` gives no warning when Target Resolution exceeds `max_image_px` | `backend/ml/openai_compat_captioner.py`, `frontend/src/components/caption/ResolutionPicker.tsx` | Pass 2A |
| **1.6** | `Check captions` & `Look for…` gate on `logprobs_probe` only, never `vision_probe` (blind models pass) | `backend/services/caption_check.py`, `frontend/src/hooks/useCheckChoice.ts` | Pass 1C |
| **2.1** | `/captioning/run` omits `is_wd14` in `is_prose_style` and tag branch (hit on `ImageDetailPage` and API callers) | `backend/routers/captioning.py`, `frontend/src/pages/ImageDetailPage.tsx` | Pass 1C |
| **2.2** | `strip_underscores` strips underscores inside tag styles despite prose-only UI label and user doc | `backend/routers/captioning.py`, `docs/dev/captioning/jobs.md` | Pass 2B |
| **2.3** | Hidden `append_tags=True` default + `delimiter_mode` (`append`/`prepend`) duplicates existing caption on tag styles | `backend/routers/captioning.py` | Pass 1C |
| **2.4** | `finish_reason == "length"` truncated captions save cleanly; Harmony/channel markers and unclosed `<think>` leak past `_strip_thinking()` | `backend/ml/openai_compat_captioner.py`, `backend/routers/captioning.py`, `backend/ml/yes_no_logprobs.py` | Pass 1C |
| **2.5** | `/pipeline` never persists `BackgroundJob.done_items` (causing `0/N images` in `LastRun`), omits `BaseException` call accounting, and finishes green when a step's provider is deleted | `backend/routers/captioning.py`, `frontend/src/pages/CaptioningPage.tsx` | Pass 1C |

### Newly discovered oversights (N1–N22)

| ID | Sev | Summary | Primary files | Target slice |
|---|---|---|---|---|
| **N1** | High | Attribute Tagger clamps ALL modes (including `1×1` and `1×1` fallback) to `512 px` and sheets to `1024 px`; UI hides cap on `1×1` | `backend/services/vision_batching.py`, `backend/services/attribute_tagger.py`, `frontend/src/components/health/BatchTaggerModal.tsx` | Pass 2A |
| **N2** | High | Visual Audit clamps `multi_part` (auto-selected) to `512 px` and `1×1` to `1024 px` with no UI mention; `analyst_plan_service` prices `1×1` at `512 px` | `backend/services/visual_audit_service.py`, `backend/services/analyst_plan_service.py`, `frontend/src/components/chat/VisualAuditReviewModal.tsx` | Pass 2A |
| **N3** | High | Ollama silently clamps images to `1024 px` JPEG q=90 and hardcodes `300 s` timeout (no UI controls), leaks PIL handle on resize, swallows errors as `""` | `backend/config.py`, `backend/ml/ollama_captioner.py`, `frontend/src/pages/SettingsPage.tsx` | Pass 2A |
| **N4** | High | In-place pixel edits (Resize, Crop, Detection Crop, Upscale, LUT, Inpaint) save `.webp` with Pillow's lossy default `quality=80` | `backend/utils.py`, `backend/services/image_service.py`, `backend/ml/upscaler.py`, `backend/ml/lut_processor.py`, `backend/ml/lama_inpainter.py` | Pass 1B |
| **N5** | Med | Target Resolution UI traps: pipeline hides picker while `buildStep1()` still submits W×H; `ResolutionPicker` hides restored custom sizes (`isCustom=false`); WD14 ignores it while picker stays shown | `frontend/src/pages/CaptioningPage.tsx`, `frontend/src/components/caption/ResolutionPicker.tsx`, `frontend/src/components/runs/RunCaptionFields.tsx` | Pass 2A |
| **N6** | Med | Export hides `jpeg_quality`, omits JPEG `subsampling=0`, re-encodes lossless `.webp` as lossy q=95, and crashes on `.tif` (`KeyError: 'TIF'`) | `backend/services/export_service.py`, `backend/routers/export.py`, `frontend/src/pages/ExportPage.tsx`, `frontend/src/components/runs/RunExportFields.tsx` | Pass 1B |
| **N7** | Med | Hardcoded JPEG `quality=90` across all vision-LLM encoders and contact sheets (no lossless/PNG option for Visual Audit artifact checks) | `backend/ml/openai_compat_captioner.py`, `backend/ml/ollama_captioner.py`, `backend/services/vision_batching.py`, `backend/services/contact_sheet.py` | Pass 3 |
| **N8** | Med | LaMa inpainting caps crops at `1536 px` and silently falls back to `768 px` on GPU OOM without informing job result or UI | `backend/ml/lama_inpainter.py` | Pass 3 |
| **N9** | Low | `int(dim * ratio)` lacks `max(1, ...)` floor in `_encode_image`, `_resize_for_ollama`, and `upscaler._resize_to_target`; `UpscaleForm` copy says "resize down" when it can upscale | `backend/ml/openai_compat_captioner.py`, `backend/ml/ollama_captioner.py`, `backend/ml/upscaler.py`, `frontend/src/components/upscale/UpscaleForm.tsx` | Pass 3 |
| **N10** | High | ComfyUI prompt/outline/rewrite silently force `max_tokens >= 8192` and skip `LlmUsage` / billed budget (batch captioning also skips `LlmUsage`) | `backend/ml/prompt_generator.py`, `backend/routers/comfy.py`, `backend/ml/openai_compat_captioner.py` | Pass 2B |
| **N11** | High | Visual Audit ignores `cfg.max_tokens` completely (`128` / `48*n+64`) and retries up to `16×` | `backend/services/visual_audit_service.py` | Pass 2B |
| **N12** | Med | Attribute Tagger overrides `cfg.max_tokens` in both directions (`min`/`max` floors + `4×`/`16×` retries) | `backend/services/attribute_tagger.py` | Pass 2B |
| **N13** | Med | Probes hardcode `PROBE_TOTAL_S = 300.0` (and `60 s` secondary vision probe); Analyst chat clamps `timeout_s < 180` up and hardcodes stream `IDLE_S = 60.0` | `backend/services/vision_probe.py`, `backend/services/logprobs_probe.py`, `backend/services/tool_probe.py`, `backend/services/chat_runner.py` | Pass 2B |
| **N14** | Med | `vision_probe` saves `ok=True` after `256 px` fallback with `max_image_px` omitted, letting downstream jobs send full resolution without warning | `backend/services/vision_probe.py`, `frontend/src/components/providers/VisionCheck.tsx` | Pass 2B |
| **N15** | Med | Local ML captioners hardcode `max_new_tokens` / sampling params and truncate silently; OpenAI-compat captioning lacks `temperature` / `THINKING_OFF` controls | `backend/ml/joycaption_captioner.py`, `backend/ml/paligemma_captioner.py`, `backend/ml/florence_captioner.py`, `backend/ml/openai_compat_captioner.py` | Pass 3 |
| **N16** | High | SettingsPage "Reset to defaults" on Quality Thresholds or Versioning wipes settings across other tabs | `frontend/src/pages/SettingsPage.tsx` | Pass 1A |
| **N17** | High | BulkEditPage "Currently selected" mutates images in other datasets while Scope count shows only current dataset | `frontend/src/pages/BulkEditPage.tsx`, `backend/routers/images.py`, `backend/services/image_scope.py` | Pass 1A |
| **N18** | High | BulkEditPage "Exclude images with quality flags" with 0 flags fails to disable Upscale and LUT, running on the whole dataset | `frontend/src/pages/BulkEditPage.tsx`, `frontend/src/components/upscale/UpscaleForm.tsx`, `frontend/src/components/lut/LutForm.tsx` | Pass 1A |
| **N19** | Med | CaptioningPage Florence-2 "Run Detection" ignores `subfolder` and `quality_flags` from `WhichImages` | `frontend/src/pages/CaptioningPage.tsx`, `backend/routers/detection.py` | Pass 1A |
| **N20** | Med | Hidden Ollama/OpenAI-compat style selector (stale `style` leaks); `ImageDetailPage` Generate/Fix ignores post-processing flags; prompt box shown for Florence-2/PaliGemma-2 while help text omits JoyCaption | `frontend/src/pages/ImageDetailPage.tsx`, `frontend/src/pages/CaptioningPage.tsx`, `frontend/src/components/captioning/PipelineStepCard.tsx`, `frontend/src/components/runs/RunCaptionFields.tsx`, `frontend/src/constants/captionStyles.ts` | Pass 3 |
| **N21** | Med | Dead `.env` keys (`thumbnail_size`, `watermark_threshold`) and dead `aesthetic_scorer._watermark_threshold()` | `backend/config.py`, `backend/ml/aesthetic_scorer.py` | Pass 3 |
| **N22** | Low | Minor mismatches: `run_plan_wakeup` `view_images` with `images_left=0`; `size_budgets` ignoring `analyst_local_history_chars < 24_000`; `existing[-40:]` prompt cap; `.caption.bak` vs `.txt.bak` copy; Settings `min="0"` vs `gt=0`; Export `nRepeats`/`resize_to` bounds; IPv6 `::1` remote-URL regex; case-sensitive `append_tags` dedupe; minor ML knobs | `backend/services/chat_runner.py`, `backend/services/analyst_context.py`, `backend/ml/prompt_generator.py`, `frontend/src/pages/SettingsPage.tsx`, `frontend/src/pages/ExportPage.tsx`, `backend/routers/captioning.py` | Pass 3 |

---

## Pass 1 — Clear bugs & data-safety fixes

Zero design controversy; land as three clean PR slices with targeted regression tests.

### Slice 1A — Bulk Edit, Settings & Detection scope safety (N16, N17, N18, N19)

- **N16 (`frontend/src/pages/SettingsPage.tsx`):** Split `handleReset` into tab-scoped resets (Quality Thresholds resets only the 8 threshold fields + `auto_unload_after_scoring`; Versioning resets only `versioning_mode`) so resetting one tab never overwrites `auto_rescan_on_open` or another tab's values.
- **N17 (`frontend/src/pages/BulkEditPage.tsx`):** Filter `selectedIds` to the current `datasetId` using `datasetByImageId` (matching `CaptioningPage.tsx`), so the Scope card count and the submitted `image_ids` always agree and no other dataset is silently mutated.
- **N18 (`frontend/src/pages/BulkEditPage.tsx`, `frontend/src/components/upscale/UpscaleForm.tsx`, `frontend/src/components/lut/LutForm.tsx`):** Add `disabled?: boolean` to `UpscaleForm` and `LutForm`, disable submit buttons when `disabled` is true, and pass `disabled={formDisabled}` from `BulkEditPage.tsx`.
- **N19 (`frontend/src/pages/CaptioningPage.tsx`):** Forward `subfolder` and `quality_flags` in `detectMutation` to `POST /detection/run`. Hide or disable `min_aesthetic_score` when Florence-2 detection mode is active (since `/detection/run` does not filter by aesthetic score) so the UI matches what executes.
- **Tests:** Frontend build + Playwright E2E checks covering Settings tab-scoped reset, BulkEdit 0-flag disable on Upscale/LUT, and cross-dataset selection scoping.

### Slice 1B — Image fidelity & Export correctness (N4, N6)

- **N4 (`backend/utils.py`, `backend/services/image_service.py`):** Update `image_save_kwargs` and `_save_kwargs` so `"WEBP"` never falls through to `{}` (Pillow's lossy `quality=80`). Detect lossless input WebP where available (preserving `lossless=True`) and otherwise save WebP at high quality (`quality=95, method=6`), keeping JPEG's `quality=95, subsampling=0`.
- **N6 (`backend/services/export_service.py`, `backend/routers/export.py`, `frontend/src/pages/ExportPage.tsx`, `frontend/src/components/runs/RunExportFields.tsx`):**
  - Map `.tif` / `.tiff` extensions to Pillow format `"TIFF"` in `_write_image()` (fixing `KeyError: 'TIF'`).
  - Add `subsampling=0` when saving high-quality JPEG (`jpeg_quality >= 90` or unconditionally via shared helper) and preserve lossless `.webp` when `output_format == "original"` rather than re-encoding lossy.
  - Add `ge=1, le=100` to `jpeg_quality` and sensible `ge=64, le=8192` bounds to `resize_to` in `backend/routers/export.py` (matching `backend/schemas/run.py`), and expose `jpeg_quality` in `ExportPage.tsx` and `RunExportFields.tsx` whenever JPEG output (or `"original"` with resize/strip) applies.
- **Tests:** Backend unit tests in `backend/tests/` verifying `.webp` save quality/lossless preservation across resize/crop/upscale/LUT/inpaint helpers, `.tif` export succeeding without `KeyError`, JPEG `subsampling=0`, and schema validation on `jpeg_quality`/`resize_to`.

### Slice 1C — Captioning security, post-processing, probes & job accounting (1.3, 1.4-path, 1.6, 2.1, 2.3, 2.4, 2.5)

- **1.4 (`contained_path`):** Gate every `Image.file_path` read in `/captioning/run` and `/captioning/pipeline` (`backend/routers/captioning.py`) with `contained_path(img.file_path, settings.datasets_dir)`, recording out-of-tree rows as failed with `utils.OUT_OF_TREE_MSG` rather than reading arbitrary host paths.
- **1.6 (`vision_probe` gate):** Require `vision_verdict(row, model)` in `caption_check.eligibility_error()` (`backend/services/caption_check.py`, shared by `look_for_service.py`), and surface vision readiness alongside `LogprobsCheck` in `useCheckChoice.ts` and Check/Look-for dialogs.
- **1.3 (`LookForRun.config`):** Refresh `LookForRun.config` in `look_for_service._run_job()` whenever live `side`, `thinking`, or observed `answer.thought` differs from the value written in `start_run()`.
- **2.1 (WD14 in `/run` & `ImageDetailPage`):** Mirror `/pipeline`'s `is_wd14` checks in `/run` (`is_prose_style = body.style not in _TAG_STYLES and not is_wd14` and `if body.style in _TAG_STYLES or is_wd14:`), and set `aiStyle` to `"tags"` when selecting WD14 on `ImageDetailPage.tsx`.
- **2.3 (`append_tags` + `delimiter_mode`):** In both `/run` and `/pipeline`, when the tag branch already merged `existing_tags` into `caption` via `append_tags`, skip the downstream `delimiter_mode` concatenation so `existing_caption` is never joined twice.
- **2.4 (Truncation & thinking leakage):**
  - Return a small structured result (or `(text, truncated)` tuple) from `openai_compat_captioner._caption_text()` so `finish_reason == "length"` marks `has_ai_artifacts = True` (and records a truncation warning in `result_data`) instead of saving cleanly.
  - Reuse `yes_no_logprobs.answer_after_thinking()` inside `routers/captioning.py`'s `_has_thinking()` / `_strip_thinking()`, adding unclosed `<think>` and lone `</think>` handling, and set `has_ai_artifacts = True` whenever stripping fires.
- **2.5 (`/pipeline` accounting & `0/N images`):** Persist `BackgroundJob.done_items` inside `/pipeline`'s image loop, add `/run`'s `except BaseException: await _record_calls_started(...)` guard, and fail the step (or record all step images in `failed_image_ids` / `failed_details`) when a step's `openai_provider` was deleted instead of completing green. Verify `LastRun` on `CaptioningPage.tsx` now reports real `done/total` counts for pipelines.
- **Tests:** Regression tests covering every item above (out-of-tree `file_path` refusal in `/run` & `/pipeline`, `vision_probe` gate in `caption_check`/`look_for`, `LookForRun.config` refresh on "Run the rest", WD14 `/run` with default style, `append_tags` + `delimiter_mode` single join, `finish_reason="length"` flagging, Harmony/channel & unclosed `<think>` stripping, and `/pipeline` `done_items` + missing-provider failure).

---

## Pass 2 — Image size caps, token ceilings, timeouts & UI transparency

Implements [decision 28](../decisions/28-provider-caps-and-captioning-defaults.md) across two PR slices.

### Slice 2A — Honest image sizing & encoding (1.1, 1.5, N1, N2, N3, N5)

- **1.1 (`Check captions` & `Look for…`):** Make `caption_check.image_side(provider)` return `max(1, provider.max_image_px)` directly instead of clamping to `MEASURED_SIDE = 768`. Update `is_measured()` to `side >= MEASURED_SIDE` (with UI copy noting *"Measured at 768 px; sending {side} px"* when higher), and display sent resolution consistently across `CheckCaptionsMode`, `CheckCaptionsDialog`, `CaptionCheckButton`, and `LookForDialog`.
- **1.5 (`LANCZOS` + Target Resolution clamp warning):** Pass `Image.Resampling.LANCZOS` to `img.thumbnail((side, side), Image.Resampling.LANCZOS)` in `openai_compat_captioner.encode_data_url()` (matching `_encode_image` and contact sheets). Add an optional `maxImagePx` prop to `ResolutionPicker.tsx` and show a clear inline warning whenever `max(targetWidth, targetHeight) > maxImagePx` across `CaptioningPage.tsx`, `PipelineStepCard.tsx`, `ImageDetailPage.tsx`, and `RunCaptionFields.tsx`.
- **N1 & N2 (Attribute Tagger & Visual Audit):**
  - Let `1×1` mode and per-cell `1×1` fallback use `provider.max_image_px` directly in both `attribute_tagger.py` and `visual_audit_service.py`.
  - Keep multi-image defaults (`512 px` per cell for `4×1`, `1024 px` total for `2×2`/`3×3`, clamped by `provider.max_image_px`) with an optional per-run resolution override, and show the exact sent pixel dimensions directly in `BatchTaggerModal.tsx` and `VisualAuditReviewModal.tsx` mode labels (e.g., `1×1 (1024 px)` vs `4×1 (4 × 512 px)`).
  - Fix `analyst_plan_service._estimate_vision_step_tokens` so `visual_audit` prices `1×1` at actual `single_px` and clamps to `provider.max_image_px`.
- **N3 (Ollama settings & robustness):** Persist `ollama_image_max_px` and `ollama_timeout_s` in DB settings (falling back to `backend/config.py` defaults), expose both in **Settings → LLM Providers → Ollama** (`SettingsPage.tsx`), close intermediate PIL `Image` handles in `_resize_for_ollama` via `try/finally`, and raise/surface HTTP & connection errors instead of returning `""`.
- **N5 (Target Resolution UI fixes):** Hide `ResolutionPicker` for WD14 in `CaptioningPage.tsx` and `RunCaptionFields.tsx`; initialize `isCustom` in `ResolutionPicker.tsx` from whether initial `(width, height)` is a non-preset custom pair; stop submitting hidden `targetWidth`/`targetHeight` in `buildStep1()` when pipeline mode hides the picker (or render Step 1's picker inside Step 1's card).
- **Tests:** Update `caption_check` / `look_for` / `attribute_tagger` / `visual_audit` / `ollama_captioner` unit tests for `max_image_px` propagation, `is_measured()`, `LANCZOS`, Ollama error surfacing, and Playwright checks for `ResolutionPicker` warnings and custom size restoration.

### Slice 2B — Hard `max_tokens` ceiling, timeouts, probes, `Send images` & `strip_underscores` (1.2, 1.4-switch, 2.2, N10, N11, N12, N13, N14)

- **1.2, N10, N11, N12 (Hard `max_tokens` ceiling):**
  - Clamp initial and retry `max_tokens` requests to `<= cfg.max_tokens` in `yes_no_image.py`, `logprobs_probe.py`, `visual_audit_service.py`, and `attribute_tagger.py` (removing `16×` overshoots and upward floors above `cfg.max_tokens`).
  - Remove `max(max_tokens, 8192)` in `backend/ml/prompt_generator.py` (`generate_prompts`, `generate_outline`, `RewriteSession.__init__`), and record `LlmUsage` + enforce daily billed token budget on ComfyUI LLM calls (`backend/routers/comfy.py`) and batch captioning (`backend/ml/openai_compat_captioner.py` / `backend/routers/captioning.py`).
  - Update the `Max tokens` tooltip in `SettingsPage.tsx` to state it is a hard upper limit (short yes/no and JSON tasks may request fewer tokens).
- **N13 (Timeouts in probes & Analyst chat):** Derive `PROBE_TOTAL_S` (and `vision_probe`'s secondary `512 px` budget) from `max(300.0, float(cfg.timeout_s))` so raising `timeout_s` in Settings up to `3600 s` actually helps slow reasoning models during probing. In `chat_runner.py`, respect low `timeout_s` rather than silently lifting `< 180` to `180 s` (or align with Settings copy) and scale `IDLE_S` with `timeout_s` so slow reasoning pauses do not prematurely time out.
- **N14 (`vision_probe` `256 px` fallback):** Record the actual passing size (`probe_px: 256`, `capped_by_probe: true`) on `vision_probe` when `max_image_px` fails and `256 px` succeeds, so `VisionCheck.tsx` displays a clear resolution warning and downstream features know `max_image_px` did not pass.
- **1.4 (`Send images` in Captioning):** Enforce `provider_sends_images(row)` in `/captioning/run` and `/captioning/pipeline`, update `SettingsPage.tsx` copy (*"Allow sending images to this provider"* covering Captioning, Analyst chat, and Checks), and disable/explain remote providers with `Send images` off in `CaptioningPage` / `StepModelPicker` / `ImageDetailPage`.
- **2.2 (`strip_underscores` prose-only):** Remove `_normalize_underscores` calls inside the `_TAG_STYLES` branches of `/captioning/run` and `/captioning/pipeline` (`backend/routers/captioning.py`), keeping underscore normalization strictly prose-only to match UI copy and `docs/captioning.md`.
- **Tests:** Backend tests pinning `max_tokens` ceiling on retries and `prompt_generator`, `LlmUsage` recording for ComfyUI/captioning, probe/chat timeout scaling, `vision_probe` `256 px` fallback metadata, `provider_sends_images` refusal in `/run` & `/pipeline`, and prose-only `strip_underscores`.

---

## Pass 3 — Polish, cleanup & minor mismatches

Land in 1–2 small PRs once Passes 1 and 2 are stable:

- **N20 (Captioning UI alignment):**
  - Forward saved post-processing flags (or expose concise toggles) on `ImageDetailPage.tsx` AI Generate/Fix instead of silently using backend defaults.
  - Reset or expose `style` cleanly for Ollama and OpenAI-compat models so a hidden stale `style` cannot silently alter `STYLE_PROMPTS` or `_TAG_STYLES`.
  - Hide the custom prompt box for Florence-2 and PaliGemma-2 (`CaptioningPage.tsx`, `PipelineStepCard.tsx`, `RunCaptionFields.tsx`) and add JoyCaption to the prompt help text.
- **N21 (Dead `.env` config cleanup):** Remove or wire `thumbnail_size` and `watermark_threshold` in `backend/config.py`, and remove dead `aesthetic_scorer._watermark_threshold()`.
- **N7, N8, N9, N15, N22 (Small fixes & disclosures):**
  - **N7:** Evaluate an optional PNG / higher-quality encoding path for `visual_audit_service.py` (so JPEG compression-artifact checks do not inspect q=90 re-compressed JPEGs) and document the JPEG encoding quality in user docs.
  - **N8:** Include an `oom_downscaled` counter/note in LaMa inpaint job `result_data` and UI toast when `768 px` fallback triggers.
  - **N9:** Add `max(1, ...)` dimension floors in `openai_compat_captioner._encode_image`, `ollama_captioner._resize_for_ollama`, and `upscaler._resize_to_target`, and update `UpscaleForm.tsx` copy where target size exceeds upscaled output.
  - **N15:** Log/flag truncation when local ML captioners (`joycaption_captioner.py`, `paligemma_captioner.py`, `florence_captioner.py`) hit `max_new_tokens`; evaluate exposing `temperature` / `THINKING_OFF` for OpenAI-compat captioning.
  - **N22:** Omit `view_images` from `run_plan_wakeup`'s tool list when `images_left=0`; apply `min(HISTORY_MAX_CHARS, local_cap)` in `analyst_context.size_budgets` when context window is unknown; disclose or widen `existing[-40:]` in `prompt_generator.py`; fix `.caption.bak` → `.txt.bak` UI/doc copy; align SettingsPage threshold `min` (`0.01` / `> 0`) with backend `gt=0`; align `ExportPage.tsx` `nRepeats` `max={1000}`; add IPv6 `::1`/`[::1]` to SettingsPage's remote-URL warning regex; make `append_tags` dedupe case-insensitive.

---

## Verification & doc sync checklist (per pass)

Run the full verification gates from `CLAUDE.md` before merging each pass:

1. **Backend:** `python -m pytest backend/tests/ -q -n auto` and `ruff check backend` (plus `python scripts/check_migrations.py` if Pass 2A adds DB columns for Ollama settings).
2. **Frontend:** `npm run build`, `npm run typecheck:e2e`, and `npx playwright test` (from `frontend/`).
3. **Docs sync (same PR as each pass):**
   - Update user docs: `docs/captioning.md`, `docs/llm-providers.md`, `docs/analyst-plan-and-run.md`, `docs/export.md` as user-visible controls/behavior change.
   - Update dev docs: `docs/dev/captioning/jobs.md`, `docs/dev/llm-providers.md`, `docs/dev/attributes.md`, `docs/dev/analyst/caption-check-job.md`, `docs/dev/analyst/look-for.md`, `docs/dev/analyst/images.md`, `docs/dev/export.md`.
   - Run `python scripts/check_docs.py` and confirm zero FAILs and no unaddressed WARNs.
4. **Retire this folder:** Once Pass 3 lands and all durable facts live in `docs/dev/` and `docs/`, archive the milestone in `docs/dev/roadmap-archive/`, remove `"docs/dev/settings-audit-plan"` from `TRANSIENT_DIRS` in `scripts/check_docs.py`, and delete `docs/dev/settings-audit-plan/`.
