# Caption jobs

This file covers what a caption job does with a model's output: the post-processing and merge fields on `CaptionJobRequest` and `PipelineStep`, the `has_ai_artifacts` flag, tag-producing styles, job queuing, requests in flight (several remote requests at once), which job the CaptioningPage panel binds to, the page's Write and Check modes and the preview count behind its run rail, and keeping sidecar writes off the event loop. How a failed caption is counted and kept durable (timeouts, empty captions, `result_data`) is `docs/dev/captioning/failures.md`. Which models a request may name is `docs/dev/captioning/model-picker.md`; the `openai_compat:` provider rows and their client are `docs/dev/llm-providers.md`.

### Captioning post-processing

`CaptionJobRequest` (in `backend/routers/captioning.py`) accepts the following fields for post-processing, merging, and job display:

| Field | Default | Effect |
|---|---|---|
| `label` | `null` | Optional display name shown in the job queue. When omitted, the router auto-generates `"{model_short} — N images"`. |
| `delimiter_mode` | `"overwrite"` | How to merge new caption with existing: `"overwrite"` replaces, `"append"` adds new text after (`existing + delimiter + new`), `"prepend"` adds new text before (`new + delimiter + existing`). Merge only runs when an existing caption is non-empty; images with no prior caption always receive just the new caption regardless of mode. |
| `delimiter` | `", "` | Text inserted between the two strings when `delimiter_mode` is `"append"` or `"prepend"`. |
| `strip_refusals` | `true` | Remove common AI refusal phrases from generated captions via `_REFUSAL_RE` compiled regex. The regex is narrowly scoped: `"This image appears to be X"` (Florence-2 PromptGen v2 standard output) is NOT stripped; only actual refusal phrasing like `"be depicting"` is matched. |
| `strip_thinking` | `false` | Strips `<think>…</think>` / `<thinking>…</thinking>` blocks and a first-line thinking preamble ("Let me think/analyze…", "I'll describe…", "Alright, let's…"). Thinking is **detected regardless** of this flag — a match always writes `has_ai_artifacts` to `quality_flags`. |
| `strip_underscores` | `false` | `word_word` → `word word` (`(?<=\w)_(?=\w)`). Prose styles: applied to the whole text. Tag styles (`_TAG_STYLES`): applied per-tag before rejoining with `, `. |
| `strip_hedges` | `false` | Strips sentence-level hedging prefixes ("It appears that…", "Possibly,…", "Looking at this image,…"), re-capitalising the remainder. Hedges are **detected regardless** — a match always sets `has_ai_artifacts`. |
| `dedupe_tags` | `false` | Tag styles only. Drops any freshly generated tag that is a whole-word subsequence of a longer tag in the same list (`tail` when `long tail` present; `shirt` when `white shirt` present) and collapses case-insensitive exact duplicates, via `subsume_tags()` in `backend/utils.py`. Applied to `new_tags` **before** the append-merge, so existing/prev tags merged in afterwards are untouched (mirrors `strip_underscores`). No-op for prose styles. (`PipelineStep.dedupe_tags` defaults `false`.) |
| `min_aesthetic_score` | `null` | Pre-filter applied in the initial DB query: only caption images with `aesthetic_score ≥` this value. `null` = no filter. |
| `exclude_flags` | `null` | Pre-filter: skip images with any of the listed quality flags set truthy; validated against `ALLOWED_FLAG_KEYS` via a `field_validator`. |
| `append_tags` | `true` | Tag styles only. When `delimiter_mode != "overwrite"`, new tags are deduplicated against the existing comma-separated `caption_text` (new tags win; remaining existing tags are appended). `false` = no merge. (`PipelineStep.append_tags` defaults `false` and merges against `prev_captions`.) |
| `save_backup` | `false` | Before calling `set_caption`, write the existing `.txt` sidecar to `.txt.bak`. `/run` only: `CaptionPipelineRequest` refuses `true` with a 422, since the pipeline loop never read it (parked; see the validator's docstring), and the page disables the box in pipeline mode. |
| `rename_on_caption` | `false` | After saving each caption, rename the image file to `{subfolder_slug}_{NNN}.ext` (or `image_{NNN}.ext` for root). Sets `is_auto_named=True`. Subfolder and original filename are fetched from the initial bulk query — no per-image DB round-trip. `/run` only, refused by `/pipeline` like `save_backup`. |
| `wd14_threshold` | `0.35` | Minimum confidence (0–1) for a WD14 tag to be included in output. Only used when `model` starts with `wd14:`. |

`PipelineStep` has its own `delimiter_mode`, `delimiter`, `strip_refusals`, `strip_thinking`, `strip_underscores`, `strip_hedges`, `target_width`, `target_height`, and `wd14_threshold` fields — all configurable per step in the UI. `save_backup` and `rename_on_caption` live on `CaptionPipelineRequest` (pipeline-wide, not per-step). `prev_captions` is fetched from the DB at the start of each pipeline step when `delimiter_mode != "overwrite"`, so the merge has the current caption text, or when the step's `custom_prompt` contains `{previous_caption}` (§ The `{previous_caption}` placeholder). On `/run`, when `delimiter_mode == "overwrite"` and `body.overwrite` is `False`, only images with empty captions are queued; append/prepend modes always process all images (the merge requires the existing caption). `/pipeline` applies the same rule once, from the request-level `CaptionPipelineRequest.overwrite` and step 1's `delimiter_mode`. **`PipelineStep` has no `overwrite`**: a per-step copy that nothing read let *Uncaptioned only* recaption everything, and the page filled it by a different rule from its `/run` call (PM-038). An old client that still sends it is ignored. The page sends `overwrite: scope !== "uncaptioned"` on both calls; `backend/tests/test_pipeline_scope.py` and `frontend/e2e/captioning-pipeline-scope.spec.ts` pin the two halves.

**An empty *Selected* scope blocks Run on the page, because the server widens `[]`.** `/run` and `/pipeline` read `image_ids: []` as "no ids" (`if body.image_ids:`) and caption the whole dataset, and *Selected* sends `overwrite: true`. The page saves its scope in the workflow blob, but the selection lives only in `selectionStore`, in memory, so after a reload *Selected* points at nothing. `CaptioningPage`'s `runBlockedReason` therefore has a scope term after the model term: `scopeBlockedReason`, set while the scope is *Selected* and `selCountForDataset` is 0, shown as a note under the scope radios. The Florence-2 detect run shares it, and it sends `selectedIdsForDataset` too, not the raw cross-dataset `selectedIds`. Unlike `BulkEditPage`, the page never demotes a stale *Selected* to *All* on load, since that would arm the recaption this check prevents. The server-side widening is left as it is, by the user's call (2026-11-14); `backend/tests/test_caption_start_scope.py` pins it, and the roadmap's Later section tracks it. The last test in `frontend/e2e/captioning-pipeline-scope.spec.ts` covers the block.

### The `{previous_caption}` placeholder

`_resolve_prompt(template, previous)` in `routers/captioning.py` is the one rule both loops use (#105): `{previous_caption}` in a custom prompt becomes the caption the image held when the job (or the step) **started**, and `""` for an uncaptioned image. `/pipeline` reads it from the step's `prev_captions` on **every** step: on step 0 that is the caption the image already had, on later steps the previous step's output. `/run` re-reads `caption_text` for its rows just before its calls start, rather than using the `existing_caption` the request's query took. The queue runs one job at a time, so a job queued behind another caption job (a dataset-wide run, then a Fix on one of its images) would otherwise refine text that job has since replaced, and overwrite its output. The re-read runs only when the caption is used, the placeholder or an append/prepend merge, the same condition as the pipeline's load, and it feeds the merge too. Either way the snapshot is per job or step, so a request sent ahead under `InOrderCalls` sees the same text a serial loop would. Before #105 step 0 was gated out, and `/run` sent the placeholder to the model literally and merged against the queued-time caption.

The frontend's "Include … caption" toggles go through `withPreviousCaption` (`frontend/src/constants/captionModels.ts`), which appends the placeholder to the prompt. With the prompt box empty it sends a fixed refine instruction instead. A custom prompt **replaces** the style preset in all three prompt-taking captioners (`custom_prompt or STYLE_PROMPTS[style]`), so a bare placeholder would send the caption alone, with no instruction. Only JoyCaption, Ollama and `openai_compat:` receive the resolved prompt; the other backends ignore custom prompts, which is what `takesPrompt` in `frontend/src/constants/captionModels.ts` encodes for the UI (`docs/dev/captioning/model-picker.md`). `ImageDetailPage`'s Fix mode is a single-image `/run` built on this, with no endpoint of its own (`docs/dev/captioning/editor.md` § ImageDetailPage caption panel). `backend/tests/test_previous_caption.py` pins both loops.

- **`has_ai_artifacts` is written** to `quality_flags` whenever `_has_thinking()` or `_has_hedges()` matches the generated caption, **regardless** of whether `strip_thinking` / `strip_hedges` are enabled (stripping is independent of detection); `strip_refusals` does **not** set this flag. The flag flows through `set_caption(..., has_ai_artifacts=)`.
- **Flag lifecycle**: because `has_ai_artifacts` describes cruft *in the caption text*, emptying the caption must clear it — an empty caption can't contain artifacts. This is enforced by `_maybe_clear_ai_artifact(img, caption_text)` in `caption_service.py`, which sets the flag to `False` (matching the quality-router convention of setting flags false rather than deleting the key) only when it is currently set and the new caption is empty/whitespace, copying the JSON dict before mutating (per the never-mutate-in-place invariant). **Call it in every caption-write path that can produce an empty caption** — it already runs in `set_caption` (manual editor + captioning save) and in the bulk paths (`bulk_edit_captions`, `find_replace_captions`); see `docs/dev/bulk-ops.md` § Bulk caption editing.
- **Tag-producing styles** (WD14, booru-style outputs, and the four JoyCaption tag styles) produce comma-separated text stored directly in `caption_text` — there is no longer a separate tags table. The `_TAG_STYLES` frozenset in `routers/captioning.py` identifies them; see `docs/dev/models/registry.md` § JoyCaption and tag styles for the definition and JoyCaption tag-style details.

### Requests in flight

M10 T2. Both loops send a remote captioner up to N requests at once, and still finish each image serially, in input order: `_run` in `routers/captioning.py` sends each image's request (up to N at once for a remote captioner), then saves it and emits SSE one image at a time, in input order. How a failed, empty or rate-limited image is counted is in `docs/dev/captioning/failures.md`.

- **The split.** Each image's work is a *call*, the captioner request in an inner `_call(item)` that holds the dispatch chain, and a *finish*: the `done_items` write (`docs/dev/captioning/failures.md` § What a failed job counts), the empty, refusal, thinking and hedge handling, the tag merge, `_backup_sidecar`, `set_caption`, rename-on-caption and the progress event. `utils.InOrderCalls` runs the calls as asyncio tasks, at most N at once, and hands the results back oldest first. The finish runs in the `async for` body on the loop's one session. Because finishing stays in input order, `done_items = i + 1` stays monotonic and equal to the event's `done`, and rename-on-caption picks the same names as a serial loop: its shared name sets are touched only in the finish.
- **N.** For `openai_compat:` it is the provider's `max_concurrent` (`docs/dev/llm-providers.md` § Model). For `ollama:` it is `ThresholdSettings.ollama_max_concurrent`, read once per job or pipeline step. Every local backend gets 1: Florence-2, PaliGemma and JoyCaption share the one GPU thread anyway, and WD14 stays as it was. `_clamp_bound` keeps it within 1 to `MAX_CONCURRENT_REQUESTS = 16` (`schemas/openai_provider.py`). N=1 is the old loop exactly, because `InOrderCalls` starts a call only when the loop asks for the next result: call k+1 starts after image k's finish.
- **Shared with analyst chats.** Each `openai_compat:` request also holds a slot of `llm_limiter.slot(provider.id, ...)` while in flight, so a job and the analyst chats on one provider/server never exceed its limit together. N above stays this job's own window. A request still waiting for a slot when Stop comes raises `llm_limiter.SlotSkipped`, is never sent, and both finish loops skip it without counting a failure. Ollama is not covered. See `docs/dev/analyst/budgets.md` § One limit per provider/server, 2-tier priority and KV-cache grace.
- **One client per job.** `_open_remote_client` builds the job's client, one per step in `/pipeline`, on an `AsyncExitStack` that closes it after the calls have drained or been cancelled. It is an `AsyncOpenAI` from `openai_compat_captioner.make_client`, or Ollama's `httpx.AsyncClient` from `ollama_captioner.make_client`. The OpenAI request is async now, so a hard cancel aborts it instead of leaving an executor thread on the socket (checked by hand on SDK 3.41: the cancel propagates, unwrapped). The image encode stays on the default pool.
- **Stop.** The loop no longer calls `raise_if_cancelled` at the top of each image. `InOrderCalls` checks the flag before each new request and sends nothing more once it is set. The requests already in flight still come back through the finish, so they are saved and counted; only then does `if calls.stopped: job_queue.raise_if_cancelled(job_id)` end the job `cancelled`. A Stop that lands after the last image's request was sent leaves the job `completed`, as before; at N above 1 that window covers up to the last N requests.
- **Measured** on 2026-11-12 against Gemini 2.5 Flash's free tier through its OpenAI-compatible endpoint, 6 small images, style `short`: 20.5 s at N=1 and 8.7 s at N=3 (2.4×), each caption on its own image. A Stop sent just after the start at N=3 ended `cancelled` with the 3 requests in flight saved and `done_items = 3`. On LM Studio with `google/gemma-4-e4b` loaded on first use, 16 images of 512 px took 29.8 s at N=1, 20.7 s at N=2, 16.2 s at N=4 (1.8×) and 16.6 s at N=8: the gain stops at the server's parallel slots, and requests above them only queue. A one-slot Strata server took 11.2 s for 8 images at N=1, 8.8 s at N=2 and 9.8 s at N=4: its log shows it still served one request at a time, so N=2 only fills the gap between requests. Requests reach the server in the order their encodes finish, so the first image can be served last; the captions are still saved in input order. The free tier then refused Gemini bursts: 9 of 16 images at N=8, and later every request once the quota was spent. Each refusal was a `RateLimitError` counted under `rate_limited` (`docs/dev/captioning/failures.md` § HTTP 429), the job ended `completed` with the 429 headline, and nothing else failed.

`backend/tests/test_in_order_calls.py` pins the helper and `backend/tests/test_caption_concurrency.py` the two loops.

### Job queuing

The backend `asyncio.Queue` in `workers/job_queue.py` runs caption and pipeline jobs serially — any number of jobs may be submitted while one is running. `enqueue()` emits a `"pending"` SSE event immediately after putting the job on the queue (before the worker picks it up), so the frontend knows the job exists right away. The worker checks the DB status after dequeuing; if a job was cancelled while pending it emits a `"cancelled"` SSE event and skips without running. The cancel endpoint (`DELETE /jobs/{id}`) accepts both `"running"` and `"pending"` status, and also calls `job_queue.request_cancel(job_id)` so a *running* caption/pipeline job sends no new request and stops once the ones in flight are saved (see `docs/dev/backend-infrastructure.md` § Job cancellation).

### Which job the CaptioningPage panel shows

The frontend tracks all submitted job IDs in `submittedJobIds: string[]`; `submittedActiveJobId` is the oldest non-terminal entry (gated only by `seenTerminalJobIds` ref, not live store status, to avoid the effectiveJobId race where the gallery invalidation never fires) — and **falls back to the most recently submitted id when every entry is terminal**, which is what keeps the panel bound long enough to render its own Done state. Without that fallback `effectiveJobId` went null on the first re-render after completion (the terminal effect mutates a ref, so the drop landed on whatever render its `invalidateQueries` triggered), the panel unmounted back to "Run captioning to see progress here", and both the "✓ Captioning complete" line and the amber failed-images badge were unreachable — confirmed with a `MutationObserver` over the whole run, not just by polling. Starting another job puts a non-terminal id back at the front of the `find`, and `submittedJobIds` resets on remount, so nothing stale is resurrected. `otherPendingJobs` (the queue list displayed in the CaptioningPage live-progress panel) is derived from `allActiveJobs` (the persistent Zustand store), not from `submittedJobIds`, so the list survives navigation/remount. `globalCaptionJob` (the fallback when `submittedActiveJobId` is null) also includes `"pending"` status for the same reason. Cancelling a pending job in either `CaptioningPage` or `TopBar` calls `useJobStore.getState().updateJob(id, { status: "cancelled" })` optimistically before the API call so the job disappears from the queue list immediately without waiting for an SSE event.


### The page's two modes

`CaptioningPage` has a **Write** and a **Check** mode (review pass rulings 4, 8 and 9 in
`docs/dev/decisions/21-dataset-analyst.md`'s amendment of 2026-12-09). The split gave the
caption check a page of its own: its panel had been stacked under Live progress on an
already crowded page. Both stay mounted and the hidden one gets the
`hidden` attribute, so a job either follows is still followed while the other shows; the
mode is `CAPTIONING_MODE_KEY`, per browser. Check mode is `CheckCaptionsMode`
(`docs/dev/analyst/caption-check-panel.md` § The panel). The rest of this section is Write mode.

- **Fold sections.** The settings are `FoldSection`s whose open state is
  `CAPTIONING_SECTIONS_KEY`, through `hooks/useFoldState.ts`, both modes in one blob. A
  closed section shows a summary the page derives (`utils/captionScope.ts` builds the
  "Which images" one). The model picker and the pipeline's step card live in
  `components/captioning/` (`StepModelPicker`, `PipelineStepCard`); prompt presets are
  `components/caption/PresetChips.tsx`, directly above the prompt, in step 1 and in each
  step card, and never behind a fold of their own (the user's ruling). **More** holds target resolution (outside a pipeline), the
  tag threshold and object detection; **Pipeline** holds the extra steps. The run rail (`cap-rail`, right of
  the settings, above them on a narrow pane) holds the count, the run button, live
  progress and Last run.
- **"Which images"** is `components/captioning/WhichImages.tsx`, shared with Check mode.
  The option is the mode's own (Write's `scope` stays in the server-saved workflow); the
  subfolder, score floor and skip flags are one set per dataset, the existing
  `CAPTIONING_FILTERS_PREFIX` blob, read by both (the user's ruling of 2026-12-09).
- **The tag threshold and object detection are always drawn**, dimmed and disabled unless
  the model is `wd14:` or `florence2*`. Target resolution keeps its old rule: hidden in a
  pipeline, where each extra step has its own.
- **The run rail's count is `POST /captioning/preview`.** `_caption_scope_stmt` and
  `_caption_id_chunks` in `routers/captioning.py` build the scope for `/run`, `/pipeline`
  and `/preview` alike, so the count is what Run queues: `queued` is `uncaptioned` when
  `not overwrite and delimiter_mode == "overwrite"`, else `images`. The page sends its own
  `overwrite` and step 1's mode, so the same call serves a pipeline. It calls once over the
  dataset (whose `images` and `uncaptioned` also count the options) and once over the
  selection, debounced. Each option shows what Run would queue with it (Uncaptioned only
  counts every image under Append or Prepend). They are keyed under
  `["caption-counts", datasetId]`, not `["images", datasetId]`: a running job invalidates
  that on every image, and each count is a full scan. A followed job's end (completed,
  failed or stopped) and a check's end invalidate the key instead. `backend/tests/test_caption_preview.py` pins `queued`
  against the `total_items` of the job a start creates.
- **The rail is sticky, so the page is its own scroller** (`height: 100%`, as ComfyPage
  is): outside pane mode `main` scrolls, and with the page div's `overflowY: auto` the
  sticky `top` counted from a div that never scrolled. Below 875px a container query puts
  the rail first instead of under every section.
- **"Last run"** (`LastRun.tsx`) is the newest finished job of the rail's types for the
  dataset, `GET /jobs/?dataset_id=…&job_type=caption,caption_pipeline&status=…&limit=1`.
  The query key carries the followed job's status, so a run that just ended appears. Old
  jobs are swept (`sweep_old_jobs`), so a dataset can honestly show none.

### Sidecar writes never run on the event loop

`_write_txt_sidecar` (`caption_service.py`) is blocking file I/O, and a bulk edit or import calls it once per image — inline, that stalls the whole server for the length of the batch. Two shapes, picked by how tight the surrounding loop is:

- **Tight loops batch.** `bulk_edit_captions` and `find_replace_captions` accumulate `(file_path, text)` pairs while assigning captions, then make **one** `run_in_executor` call to `_write_sidecars_async(pairs)` **before** `db.commit()` — one hop per batch, since a hop per tiny file costs more than the write. Keeping it before the commit preserves the fail-before-commit ordering the inline writes had. Use this helper for any new batch caption path.
- **Already-slow loops hop per file.** The captioning loop (`routers/captioning.py::_backup_sidecar`, for `save_backup`) and the standalone caption import (`dataset_service.py::_copy_caption_file_sync`) are GPU- or disk-dominated per item, so a per-image executor hop is free. Folder import writes the sidecar *inside* `_ingest_file_sync`, which already runs in an executor — zero extra hops. Export's `_write_sidecar` is wrapped to match its `_write_image`/`_write_mask` siblings.

The ORM caption assignment always stays on the event loop: `Image.caption_text` must be set by attribute assignment or `caption_token_count` goes stale (`docs/dev/shared-utilities.md`). Sync helpers therefore return the text rather than touching the session.
