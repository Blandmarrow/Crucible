# Images in the chat: gates, vision check, and payload

**Status: living.** M12 follow-up batch F1; rulings in decision 21's batch F amendment
(`docs/dev/decisions/21-dataset-analyst-followups.md`). The shared image-sending layer: the
gates an image must pass, the per-model vision check (which also measures per-model
`image_tokens`), and the JPEG payload that carries the pixels. How chat turns carry images
— user attachments, dragging cards onto a chat pane, and `view_images` — lives in
[images-chat.md](images-chat.md). The Images category's place among the others is in
[chat.md](chat.md) § Privacy: three layers; the probe rules the vision check copies are in
[tools.md](tools.md) § The probe; the family hub is [../analyst.md](../analyst.md).

## Where things live

- `backend/services/analyst_images.py`: `image_gate`, `encode_for_chat`, `image_part`,
  `IMAGE_TOKENS`, `probe_image_px`, `fallback_image_tokens`, `image_tokens_for`,
  `image_tokens_for_size`, `request_chars`.
- `backend/services/model_probes.py`: automated probe orchestrator (`probe_all`,
  `run_manual_probe`, `ensure_for_job`, `ensure_for_chat`, `ensure_vision_run_step0`,
  `check_vision_start_eligible`).
- `backend/services/vision_probe.py`, `POST /providers/{id}/probe-vision`,
  `openai_providers.vision_probe` (migration `b7d3f9a1c5e8`), and
  `schemas.openai_provider.VisionProbeEntry`, `vision_verdict`, and `vision_entries`.
- `backend/services/probe_round.py`: the streamed round the tool probe and the vision
  check share.
- `ImagesOut` on `POST /chats/{id}/preview-context` (`backend/schemas/chat.py`).
- `frontend/src/components/providers/VisionCheck.tsx`, on `ProbeCheck.tsx` with
  `ToolCheck` and `LogprobsCheck`, and `OtherModelsChecked.tsx` with `probeVerdicts.ts`
  (§ The vision check); the Images line in `frontend/src/components/chat/ContextDialog.tsx`.

## The gates

`image_gate(provider, model, privacy)` is the one reader of the gates. It returns None
when an image may go, or the first gate that is shut, in the order the user would fix them:

1. `no_provider`: the chat has none.
2. `privacy`: the chat's Images category is off (`effective_privacy`).
3. `send_images`: the provider's switch is off (`provider_sends_images`), the same switch
   the caption check reads ([caption-check.md](caption-check.md) § Which providers may
   receive images).
4. `unchecked`, `failed`, or `capped_by_probe`: the model has no vision verdict, failed it,
   or only passed the 256 px fallback (`vision_verdict`, which tells them apart: `unchecked`
   auto-probes on first use when Send images and the chat's Images toggle are on — or can be
   run manually — while `failed` and `capped_by_probe` stay blocked until re-checked or
   switched).

The caps of ruling 8 (updated in Decision 25 Step 4) are the last gate: 8 images per
message (`MAX_ATTACHED_IMAGES`, [images-chat.md](images-chat.md) § Attachments), and
`Sizing.max_images_per_reply` shared across `view_images` and `view_training_samples` in one reply (configurable in
Settings → Analyst, `1`–`10,000`, defaulting to `16` for local/free providers and `8` for
billed providers; one call may use all images left, while omitting `limit` defaults to
`min(VIEW_PER_CALL, max_images_per_reply)` = 4 when at least 4 are allowed). The preview route returns the gate as `images: {sendable, reason, view_per_call, view_per_reply}`
(with `reason` including `"capped_by_probe"`, and both view caps set to the chat's resolved
`max_images_per_reply`), alongside `tools_probe_held_off` and `vision_probe_held_off` on
`PreviewOut`, and "What gets sent" shows it under the Images box, with a **Check vision**
button when the reason is `unchecked`, `failed`, or `capped_by_probe`; it states `view_images`'
per-reply cap from `view_per_reply` rather than keeping a copy.

**The Images category follows the other categories' rules**: off for a billed provider and
on for a free one when nothing is saved. Until batch F it was reserved, and the UI left
it out of every set it saved, so **a set saved before F follows Captions**
(`LATER_CATEGORIES`): a set narrowed to numbers only must not switch Images on. An image
says as much about a dataset as a caption does, which is why Captions is its kin. **It
narrows and never widens** (`NARROW_ONLY`): a set without Images gives it Captions' value
only where the layer beneath had it on, so a chat's set from before F cannot turn Images
on over the provider's own "Images off", nor a billed provider's old set over its default
(the F1 review; Sources and Prompts keep the plain rule). The category says whether the
user allows images; whether an image can go at all is the gate's question, so the box can
be on while the line under it says why nothing would go.

**History.** A reply whose manifest says it sent images is withheld once Images is off, by
the rule that withholds a reply for any category ([chat-history.md](chat-history.md)
§ History). A reply with no manifest counts as having seen every category but images, since
no reply before batch F could see them. A reply's manifest records `images.sent` as true
only when its send carried pixels ([images-chat.md](images-chat.md) § Attachments).

## The vision check

`vision_probe.probe` draws a white square image at the provider's `max_image_px` (clamped
to `[128, MAX_PROBE_IMAGE_PX]` where `MAX_PROBE_IMAGE_PX = 4096` so an uncapped setting
cannot OOM Pillow; generated on the default executor) with one shape in the proportional
middle half (`size // 4` margin on each side): a colour from red, green and blue and a
shape from circle, square and triangle, picked at random (`_pick`). It asks the model to
name both in two words. Nine combinations, so a model that cannot see passes by guessing
one time in nine. A logprobs pass does not count: a model that cannot see can still answer
"yes". A third word, the background's colour, was tried and dropped on 2026-12-12: the
model it was meant to fail sees colours fine wherever an image has contrast
([trial-runs-m12.md](trial-runs-m12.md) § Batch F, images).

- **The chat's request shape.** One user turn whose content is the image part, then the
  question (the order the logprobs probe proved on local servers), sent through
  `probe_round.round_trip`, the streamed path the chat uses. No tools, no system message,
  no temperature, the provider's Max tokens.
- **Two-point `vision_probe` regime classification (`512 px` + `max_image_px`).**
  Following the 2026-12-25 five-model measurement ([trial-runs.md](trial-runs.md) § Real
  image token counts) and M13 Phase 1 trials (`backend/scripts/attribute_trials_report.md`),
  a passing primary check with server-reported `result.tokens_in` computes
  `measured = result.tokens_in - estimate_tokens(len(PROBE_PROMPT))`. When `measured` falls
  within `[MIN_MEASURED_IMAGE_TOKENS, MAX_MEASURED_IMAGE_TOKENS]` (`32..65,536`, filtering
  out servers that omit image tokens from `usage.prompt_tokens`), `_verdict` classifies the
  model via `vision_batching.classify_vision_regime` and stores `image_tokens`,
  `max_image_px`, `vision_regime`, and `recommended_batch_mode` at any measured size (plus
  `image_tokens_512` whenever measured at `512 px`). Only the secondary `512 px` call
  (`_probe_512_tokens`) requires `drawn_px > 512`, distinguishing `flat_cost`
  (`contact_sheet`) from `area_scaled` (`multi_part`) alongside `low_ceiling` (`1x1`) and
  `single_point` (`1x1`) (no DB migration; older entries omit them and malformed values
  coerce to `None`).
- **Secondary `512 px` deadline scaling & stale-resolution hint.** `_probe_total_s(cfg)`
  scales the total probe deadline with `max(PROBE_TOTAL_S, cfg.timeout_s)`, and
  `_probe_512_tokens` is capped at `min(total_s / 2, avail)` (minus a safety margin, and
  skipped if too little remains) so a slow primary pass is never lost to a `502`. If the
  secondary `512 px` call fails or times out, the primary pass is kept intact and degrades
  safely to `low_ceiling` (when `<= 450`) or `single_point` (`1x1`). Because the `256 px`
  fallback and `512 px` second point are mutually exclusive, the billed budget pre-check
  covers at most two calls. Editing `max_image_px` keeps the vision pass (`ok: true`) so
  the user is not blocked from sending images; `image_tokens_for` ignores the stale count
  until re-checked, and `VisionCheck.tsx` (in both Settings and `ContextDialog.tsx` for the
  chat's own model, default or not, while images are sendable) displays a small re-measure
  hint when `verdict.max_image_px !== clampProbePx(provider.max_image_px)`.
- **256 px retry when a large probe image fails.** Because Crucible never upscales smaller
  dataset images, a high `max_image_px` (up to `4096` px) with small images is a supported
  setup. If a check drawn larger than `SIZE` (`256` px) fails with `rejected` or `context`,
  `_verdict` retries once at `256` px. If that retry passes, Check vision stores `ok: true`
  with `probe_px: 256`, `capped_by_probe: true`, and `failed_px: <drawn_px>` (and no
  `image_tokens`/`max_image_px` measurement, falling back to `fallback_image_tokens`), so
  `VisionCheck.tsx` displays an amber resolution warning prompting the user to lower
  `max_image_px` and re-check, and downstream vision jobs (`caption_check`, `look_for`,
  `attribute_tagger`, `visual_audit`, and `analyst_images.image_gate`) refuse to run while
  `failed_px` still matches the provider's current probe size (`vision_probe_capped_px`).
  Only if the `256` px retry is also `rejected` (or answers wrong/empty)
  does Check vision store `ok: false`; any other retry failure (including `context`) raises
  `502` and leaves any earlier pass untouched.
- **Thinking written inline is cut first** (`yes_no_logprobs.answer_after_thinking`, the
  caption check's cut): only the text past the last `</think>` or channel marker is read,
  and a reply still thinking when Max tokens ran out is the 502 case, not a wrong answer.
- **The read** (`read_answer`): the drawn colour and no other of the three, and a word for
  the drawn shape and none for another. A shape's words are lenient ("disc", "oval",
  "rectangle"), since a model fails only by naming the wrong one or two.
- **Stored**: a pass (with optional `image_tokens`, `max_image_px`, `image_tokens_512`,
  `vision_regime`, and `recommended_batch_mode`), a wrong or empty
  answer, and a `rejected` 4xx, often a server saying the model takes no images; the detail
  carries its scrubbed message. **Not stored** (502): any other failure, a reply cut off at
  Max tokens before it answered, or the probe deadline `max(PROBE_TOTAL_S, cfg.timeout_s)` (`PROBE_TOTAL_S = 300 s`).
- **Refused (409)** when Send images is off, while a check of the same model runs (the
  `_probing` guard, taken before the first await), and for a billed provider when today's
  budget could not cover the check: the primary call (`cfg.image_tokens`, the prompt, and a
  full reply) plus at most one second call (`IMAGE_TOKENS`, the prompt, and a full reply —
  covering either a `256 px` fallback retry or, when `drawn_px > 512`, the `512 px` second
  point) whenever `probe_image_px(max_image_px) > SIZE`.
- **Stored only against the server checked**: the base URL, whether it bills and the
  switch are compared before the write, and PATCH clears `vision_probe` with the other
  verdicts on a new address or a change in billing.
- **Check on first use & `probe-all`.** `services/model_probes.py` automates missing checks:
  vision jobs (`caption_check`, `look_for`, `attribute_tag`, `visual_audit`) and plan approval
  accept unchecked models (still refusing `send_images=False`, stored failures, and
  `capped_by_probe` with 409) and run `vision_probe` at job Step 0 (`ensure_for_job`) before
  resolving batch sizing. Analyst Chat runs `vision_probe` at turn start (`ensure_for_chat`)
  only when `send_images` and the chat's `Images` privacy category are both ON (off by default
  for billed providers). `POST /providers/{id}/probe-all` also re-measures passing vision
  entries whose stored `max_image_px` is stale (`vision_is_stale_px`).
- **Shown per model**: Settings → LLM Providers renders `ProviderCapabilities` (a one-click
  **Check all** button above `ToolCheck`, `LogprobsCheck`, and `VisionCheck` for the default
  model), and `OtherModelsChecked` (`frontend/src/components/providers/`) lists every other
  model in `vision_probe` under it. Without that line, a chat's check on its own model was
  saved but looked lost from Settings. The badge words live in `probeVerdicts.ts`, shared
  by the check and the line; the logprobs and tools checks use the same pair.

`probe_round.py` is the tool probe's former `_round` and `_record_usage`, moved so the
two probes share one path: a slot of the provider's limit, `make_client`, the chat's two
time limits, and a usage row with no chat under the rule a reply follows. Its
`request_chars` delegates to `analyst_images.request_chars` so a large probe JPEG never
counts its base64 bytes as prompt tokens when a server omits usage.

The fake LLM answers the check by looking (`_vision_answer` in `backend/tests/fake_llm.py`):
the centre pixel gives the colour and the proportional box corners give the shape at any
square size (`>= 64` px), so unit tests and e2e see a real pass at any `max_image_px`.

## The payload

`encode_for_chat(row, provider)` proves the stored path inside the datasets folder with
`utils.contained_path` before it reads a byte, since the bytes leave the machine, and
returns None for a path outside it. `encode_data_url` then runs on the default pool (CPU
work, never the GPU thread): `open_rgb` applies EXIF orientation, the image is shrunk with
`Image.Resampling.LANCZOS` to the provider's `max_image_px` on its long side (never
enlarged), and re-encoded as a JPEG (`quality=90`) that carries no metadata, so no EXIF or
GPS block goes with it. `image_part` wraps the URL as a content part. Pixels go out only
through `build_context` and `render_tool_result`, the analyst's first invariant
(`docs/dev/analyst.md` § Invariants); a text tool item may not carry the Images category.
During `chat_runner.run_plan_wakeup`, the tool list is kept identical to interactive turns
to preserve the server's KV-cache prefix, while the wakeup prompt forbids `view_images` and
both `analyst_tools._view_images` and `analyst_tools._view_training_samples` refuse any call
with `ctx.in_wakeup=True`.

**Visual Audit encoding & `1×1` sizing.** Unlike chat and batch tagging (JPEG `q=90`),
`visual_audit_service.py` defaults to lossless PNG (`lossless_images=True`,
`compress_level=1` in `_encode_image_for_audit` and
`vision_batching.encode_multi_part_urls(..., lossless=True)`) so compression-artifact
audits inspect real pixels; `PlanApproveRequest` / `PlanResumeRequest` expose an opt-in
`visual_audit_lossless_images=false` toggle to switch to JPEG `q=90`. Its `1×1` mode and
per-cell `1×1` fallback follow `provider.max_image_px` directly (Decision 28), while `4×1`
keeps its `512 px` per-cell default clamped by `provider.max_image_px`.

A file that cannot be read raises as `open_rgb` does; a caller sending several images
catches it per image, so one bad file does not fail the turn.

**Per-model token resolution (`image_tokens_for` and `image_tokens_for_size`).**
`IMAGE_TOKENS` (`1,000`, equal to `yes_no_call.IMAGE_TOKENS`) is the flat fallback up to
`DEFAULT_IMAGE_PX` (`1024`). `image_tokens_for(provider, model)` returns the passing vision check's measured
`image_tokens` when `entry.max_image_px == probe_image_px(provider.max_image_px)` (clamped
to `128..4096` so uncapped values stay usable), and otherwise falls back to
`fallback_image_tokens(max_image_px)`: `1,000` at `<= 1024` px and linear upward scaling
`min(ceil(1000 * px / 1024), 4000)` above `1024` px (close to Qwen 3.8 27B's ~2,119 tokens
at `2048` px while capping uncapped settings). For attached images with known `(width,
height)`, `image_tokens_for_size` avoids charging small images at a large `max_image_px`
price (since Crucible never upscales): compact measured models (`<= 1,000`) keep their
measured count; heavier measured models (`> 1,000`) scale down by sent pixel area relative
to `probe_image_px(max_image_px)^2`, floored at `IMAGE_TOKENS` (`1,000`) so flat-cost
models like Gemini (`~1,089` tokens at any size) are never under-counted; and unmeasured
models evaluate `fallback_image_tokens` at the actual sent long side. `build_context`,
`chat_runner.provider_snapshot`, `_request_chars`, `_run_tools`, `images_fitting_window`,
and `effective_tool_turn_chars` read these resolved values; the server's own usage still
decides the budget.

## The live check (2026-12-12)

On a throwaway instance with Gemini 2.5 Flash (Send images ticked, since it is remote and
billed), **Check vision** passed in 1.6 s: "Passed: the model named the red square." A chat
on it then read the gate in each state through `preview-context`: Images off by the billed
default (`privacy`), sendable once the chat turned Images on, `send_images` with the
switch off, and `unchecked` for another model on the same provider.

## Tests

`backend/tests/test_vision_probe.py` (the fake's reader against all nine drawings across
sizes `128..2048`, the read, drawing at `max_image_px` with `4096` clamp, measuring and
storing `image_tokens`/`max_image_px`, stale `max_image_px` fallback without clearing the
pass, `256` px retry when a large probe is rejected or overflows context, two-call billed
budget check when `max_image_px > 256`, `probe_round.request_chars` ignoring base64 when
usage is omitted, each stored failure, no verdict, the deadline, the switch, a double-click,
the budget, model choice, the clear on a server change, malformed entries),
`test_analyst_images.py` (each gate and their order; `image_tokens_for`,
`image_tokens_for_size`, `fallback_image_tokens`, and custom-token `request_chars`; the
payload's size, orientation, stripped metadata and refusal outside the tree),
`test_analyst_context.py` (Images changes no context text in F1, follows Captions in an
older set, and withholds only a reply that saw images) and `test_chats_http.py` (the
defaults, the 422 lifted, the preview's gate). The e2e journey is
`frontend/e2e/chat-images.spec.ts`.
