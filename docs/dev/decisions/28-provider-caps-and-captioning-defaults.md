# Decision 28: Provider caps, Send images in captioning, and prose-only underscore normalization

*Index: [decisions.md](../decisions.md).*

- **Date:** 2026-12-29.
- **Status:** **Decided** (2026-12-29, by the user; Pre-M14 Settings & Pipeline Hardening).
  Amends [decision 21](21-dataset-analyst.md) (Phase 5 caption check `768 px` / `Send images`
  scope and token budgets).
- **Decision:**
  1. **Honest image size caps:** `Check captions`, `Look for…`, and `1×1` mode (plus per-cell
     `1×1` fallback) in Attribute Tagger and Visual Audit follow `provider.max_image_px`
     directly instead of silently clamping to `768 px`, `512 px`, or `1024 px`. `Check
     captions`'s measured badge (`is_measured()`) allows `side >= 768` (noting it was
     measured at `768 px`). Multi-image modes (`4×1`, `2×2`, `3×3`) retain sensible
     per-cell/sheet defaults clamped by `provider.max_image_px`, always display the exact
     sent pixel size right in the mode label, and allow overriding. Ollama exposes
     `ollama_image_max_px` and timeout in **Settings → LLM Providers → Ollama**.
     `encode_data_url()` switches to `Image.Resampling.LANCZOS`, and `ResolutionPicker`
     warns whenever Target Resolution exceeds `provider.max_image_px` or Ollama's cap.
  2. **`provider.max_tokens` is a hard ceiling everywhere:** No feature, probe, or cutoff
     retry may request more tokens than `provider.max_tokens`. Short structured tasks
     (`Check captions`, `Look for…`, `Attribute Tagger`, `Visual Audit`) may keep smaller
     starting budgets for speed, with retries clamped to `provider.max_tokens`. Remove the
     upward `max(max_tokens, 8192)` clamp in `backend/ml/prompt_generator.py`.
  3. **`Send images` applies to Captioning too:** `/captioning/run` and
     `/captioning/pipeline` enforce `provider_sends_images(row)` alongside
     `contained_path(..., settings.datasets_dir)`. Local servers still default to `On`,
     while remote providers with `Send images` off refuse image uploads with a clear UI
     prompt to enable it in Settings.
  4. **`strip_underscores` is prose-only:** `_normalize_underscores` runs only on prose
     caption styles, leaving booru/tag styles untouched to match the UI label (*"Normalize
     underscores in prose"*) and `docs/captioning.md`.
- **Rationale:**
  - Users configuring `max_image_px` ("Min 128 px; no upper limit") and `max_tokens` in
    Settings expect those settings to govern what Crucible actually sends. Silent `512 px` /
    `768 px` / `1024 px` clamps degrade detail-sensitive workflows like `Look for…` and
    Visual Audit, while upward token overrides (`8192` / `16384`) break small-context local
    servers and user spend limits.
  - A user who turns **Send images** off for a remote API expects zero dataset images to be
    uploaded to that provider by any feature, including batch and single-image captioning.
  - Booru tags (`long_hair`, `1girl`) frequently retain underscores intentionally for LoRA
    training; stripping them behind a checkbox labeled "in prose" silently corrupts tag
    datasets.
- **Rejected alternatives:**
  - **Keeping hidden `768 px` / `512 px` single-image caps with tooltip-only disclosure:**
    still prevents users from inspecting fine visual details or blur/watermarks at their
    configured `max_image_px`.
  - **Leaving Captioning exempt from `Send images`:** leaves a privacy surprise whenever a
    remote provider is configured for text-only Analyst or ComfyUI prompt use.
  - **Relabeling `strip_underscores` to cover tags too:** mixes two distinct behaviors; tag
    underscore rewriting belongs in an explicit separate option or Bulk Edit / Tag
    Consolidation.
- **How it's verified:** Landed in Pre-M14 Settings & Pipeline Hardening (Passes 1–3,
  archived in
  [pre-m14-settings-pipeline-hardening.md](../roadmap-archive/pre-m14-settings-pipeline-hardening.md)),
  with durable rules recorded in `docs/dev/captioning/jobs.md`, `docs/dev/llm-providers.md`,
  `docs/dev/attributes.md`, `docs/dev/analyst/caption-check-job.md`,
  `docs/dev/analyst/look-for.md`, and `docs/dev/analyst/images.md`, and verified by
  regression tests across `test_pass2a_*.py`, `test_pass2b_*.py`, `test_pass3_*.py`, and
  Playwright UI specs.
