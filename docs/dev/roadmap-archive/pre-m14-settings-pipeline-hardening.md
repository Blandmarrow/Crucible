# Pre-M14 — Settings & Pipeline Hardening

**Status: archive (landed 2026-12-29).** *Record for the Pre-M14 hardening line in the
[roadmap](../roadmap.md#landed).* Direction approved by the user in
[decision 28](../decisions/28-provider-caps-and-captioning-defaults.md) (amending
[decision 21](../decisions/21-dataset-analyst.md)). Resolved all **11 handover items**
(`1.1–1.6`, `2.1–2.5`) and **22 newly audited findings** (`N1–N22`) across Passes 1–3 on
`fix/settings-pipeline-hardening`.

Durable subsystem records live in `docs/dev/captioning/jobs.md`,
`docs/dev/llm-providers.md`, `docs/dev/attributes.md`,
`docs/dev/analyst/caption-check-job.md`, `docs/dev/analyst/look-for.md`,
`docs/dev/analyst/images.md`, `docs/dev/analyst/chat-history.md`, `docs/dev/export.md`,
`docs/dev/settings.md`, and `docs/dev/models/lifecycle.md`; user-facing docs were updated
in `docs/captioning.md`, `docs/llm-providers.md`, `docs/analyst-plan-and-run.md`,
`docs/export.md`, and `docs/editing.md`.

## Landed passes

- [x] **Pass 1A — Bulk Edit, Settings & Detection scope safety (`N16–N19`):** tab-scoped
  Reset/Save on `SettingsPage.tsx` (Quality Thresholds vs. Versioning never clobber
  `auto_rescan_on_open` or another tab), dataset-scoped `selectedIds` filtering on
  `BulkEditPage.tsx`, `disabled` propagation to `UpscaleForm`/`LutForm` when 0 exclude flags
  are selected, and forwarding `subfolder`/`quality_flags` in Florence-2 `detectMutation`
  while hiding unsupported `min_aesthetic_score`.
- [x] **Pass 1B — In-place WebP fidelity & Export correctness (`N4`, `N6`):**
  `utils.is_lossless_webp` RIFF chunk inspection + `image_save_kwargs` preserving lossless
  WebP (`lossless=True`) and saving lossy WebP at `quality=95, method=6` across Resize,
  Crop, Detection Crop, Upscale, LUT, and Inpaint; Export `.tif`/`.tiff` → `"TIFF"` mapping
  (`_EXPORT_FORMAT_ALIASES`), JPEG `subsampling=0`, lossless WebP preservation in
  `"original"` mode, `jpeg_quality` (`1–100`) & `resize_to` (`64–8192`) schema validation,
  and exposed `JPEG quality` UI in `ExportPage.tsx` and `RunExportFields.tsx`.
- [x] **Pass 1C — Captioning security, probes, post-processing & `/pipeline` accounting
  (`1.3`, `1.4-path`, `1.6`, `2.1`, `2.3`, `2.4`, `2.5`):** `contained_path` gate in
  `/captioning/run` and `/captioning/pipeline`; `vision_probe` gate alongside
  `logprobs_probe` in `caption_check.eligibility_error` (shared with Look for);
  `LookForRun.config` refresh on resume and mid-run thinking; WD14 `is_wd14` parity in
  `/run` and `ImageDetailPage.tsx`; `append_tags` single-join guard preventing double
  concatenation under `delimiter_mode`; `CaptionResult(text, truncated)` flagging
  `finish_reason == "length"` with `has_ai_artifacts` and `result_data["truncated"]`;
  `yes_no_logprobs.answer_after_thinking()` reuse for Harmony/channel/unclosed `<think>`
  stripping; and `/pipeline` per-image `BackgroundJob.done_items`, `BaseException` call
  accounting, and fail-fast handling for deleted step providers.
- [x] **Pass 2A — Honest image sizing, Ollama settings & `ResolutionPicker` fixes
  (`1.1`, `1.5`, `N1`, `N2`, `N3`, `N5`):** `caption_check.image_side(provider)` following
  `provider.max_image_px` directly with `is_measured()` checking `side >= 768`; `1×1` mode
  and `1×1` fallback of Attribute Tagger and Visual Audit using `provider.max_image_px`
  directly (with optional per-run `image_px` override in `BackgroundJob.config`, exact sent
  pixel labels in UI, and accurate `analyst_plan_service` pricing); `encode_data_url()`
  upgraded to `Image.Resampling.LANCZOS`; DB-backed `ollama_image_max_px` and
  `ollama_timeout_s` (migration `e5a2c7b4d8f1`) with Settings UI, PIL handle cleanup, and
  error surfacing; `ResolutionPicker` cap warnings, custom-pair restoration, WD14 hiding,
  and pipeline hidden-size fix.
- [x] **Pass 2B — Hard `max_tokens` ceiling, timeouts, probes, `Send images` &
  `strip_underscores` (`1.2`, `1.4-switch`, `2.2`, `N10–N14`):** `cfg.max_tokens` hard
  ceiling across `yes_no_image`, `logprobs_probe`, `visual_audit_service`,
  `attribute_tagger`, and `prompt_generator.py` (removing the upward `8192` floor);
  `LlmUsage` (`source="batch_job"`) and daily billed budget enforcement on ComfyUI LLM calls
  and batch captioning; `_probe_total_s(cfg)` scaling (`max(300.0, timeout_s)`) in all three
  probes and direct `first_token_limit` + scaled `idle_limit` in `chat_runner.py`;
  `vision_probe` `256 px` fallback metadata (`probe_px`, `capped_by_probe`, `failed_px`)
  with amber warning in `VisionCheck.tsx`; `provider_sends_images(row)` enforcement in
  `/captioning/run` and `/captioning/pipeline`; and strictly prose-only `strip_underscores`.
- [x] **Pass 3A & 3B — UI alignment, Visual Audit lossless PNG, LaMa OOM visibility &
  cleanup (`N7–N9`, `N15`, `N20–N22`):** `ImageDetailPage` and `SelectionToolbar`
  collapsible Post-processing controls; exposed `ollama`/`openai_compat` styles with
  `coerceStyleForModel`; `takesPrompt`-gated custom prompt box; OpenAI-compat `temperature`
  and `disable_thinking` controls; local ML captioner `hit_token_limit()` truncation
  flagging; Visual Audit lossless PNG default (`compress_level=1`) with opt-in JPEG `q=90`
  toggle on `PlanCard` and encoding badges in `VisualAuditReviewModal`; LaMa
  `oom_downscaled` reporting and `768 px` low-VRAM warning toast; `max(1, ...)` resize
  dimension floors and updated `UpscaleForm` copy; removal of dead `.env` keys
  (`thumbnail_size`, `watermark_threshold`) and `aesthetic_scorer._watermark_threshold()`;
  and minor fixes (`ctx.in_wakeup` `view_images` guard — tool list intentionally kept
  identical to interactive turns to preserve local KV-cache and API prompt-cache prefixes,
  with `images_left=0` and prompt instruction preventing calls — `size_budgets`
  `local_cap < 24_000` ceiling, `.txt.bak` copy, Settings field `min` bounds & IPv6 `::1` regex,
  Export `nRepeats` `max={1000}`, case-insensitive `append_tags` dedupe).
- [x] **Branch review hardening pass (Findings #1–#20 & swept-job resume):** caption budget-stop
  `not_sent` accounting and run stage failure; run preflight checks for Send images and daily
  budget (`run_service.py` + `RunsPage.tsx`); truncated ComfyUI JSON salvage without
  line-split junk; 16-bit greyscale (`I;16`/`I`/`F`) scaling in JPEG export; `capped_by_probe`
  enforcement (`vision_probe_capped_px`) across all vision jobs; immediate stop at
  `max_tokens` ceiling in Visual Audit and Attribute Tagger; fresh-on-open Captioning default
  seeding in `ImageDetailPage` and `SelectionToolbar` with `save_backup` kept off by default
  outside Captioning, plus toolbar 409 error surfacing, Send images blocking, Temperature /
  Disable thinking, and `ResolutionPicker` cap warning; Visual Audit one-shot PNG-to-JPEG
  fallback (`jpeg_fallback_count`) and null badges for legacy/swept runs; accurate yes/no
  cut-off Max-tokens advice; `coerceStyleForModel` WD14/`detailed` fixes and `runForms.ts`
  style coercion + >8192 resize clamping; clamped `describe_plan_step` resolution label and
  swept-job `image_px` resume forwarding; `daily_budget` toasts in `TopBar.tsx`;
  `CaptionCheckButton` `missingChecksMessage`; and Run Detection helper wording.
