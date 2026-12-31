# The caption check: the probe and the job

**Status: living.**

The half of the caption check that asks the model: the logprobs probe that decides whether a
model may be asked, and the `caption_check` job that asks it, with its scope, modes, billing,
outcome and retry. Where a verdict is stored, when it goes stale, the filter and sort, the
snapshot mirror, which providers may receive images and the two findings are in
[caption-check.md](caption-check.md); the UI that starts a check and shows the verdict, and
the live check with a real model, are in [caption-check-panel.md](caption-check-panel.md).
Why VQAScore is [caption-agreement.md](caption-agreement.md).

## The logprobs probe

`POST /providers/{id}/probe-logprobs` (`backend/services/logprobs_probe.py`) asks one model one
question about a small image it draws itself and stores
`openai_providers.logprobs_probe[model] = {ok, checked_at, detail, thinking}`, copying the
tool-call probe's rules (`tools.md` § The probe): the double-click guard, the billed budget
check, one deadline, nothing stored when inconclusive, nothing stored if the server changed
meanwhile, and the column cleared with `tools_probe`. Two things differ:

- **It refuses (409) unless `provider_sends_images`**, since the probe itself sends an image.
- **Thinking & limits.** It asks with thinking off first (`reasoning_effort: "none"` and
  `chat_template_kwargs.enable_thinking: false`, cap `min(8, cfg.max_tokens)`), without that
  body if the server rejects it, and with room to think (`min(4096, cfg.max_tokens)`) when
  the reply is cut off or shows thinking; `thinking` records which mode answered. Both caps
  obey `cfg.max_tokens` (Decision 28), and the overall deadline scales with the provider's
  timeout via `_probe_total_s(cfg)` (`max(PROBE_TOTAL_S, cfg.timeout_s)`). The measurement
  found models that ignore every off switch (`caption-agreement.md`).

`backend/ml/yes_no_logprobs.py` holds the question and the read, ported from the harness's
`vqa_ask` for the probe and 5b-2's job to share: it drops tokens up to the last `</think>`,
takes the first yes/no token, and sums yes and no over its `top_logprobs`. When one side is
missing from the top 20, its probability is bounded by the smallest one listed for another
token, so the log-odds stays finite. Never by the listed side itself: a server that lists
only the sampled token would score every answer 0, so that is no reading, and the probe
fails. A call refused with a 4xx is not charged to a billed budget. The fake LLM (`backend/tests/fake_llm.py`) answers "yes" with logprobs
whenever a request asks for them.

**Channel-format thinking.** Some models write their thinking into `content` with a
channel marker, with no `</think>` and no reasoning field. `muse-glimmer-30b` in LM Studio
does: `to=self<|message|>…` for the thinking, then `to=user<|message|>no`. Its thinking
restates the question, so the first yes/no token was the echo's " yes". `read_yes_no` now
reads past the last `to=user<|message|>` or `<|channel|>final<|message|>` (Harmony), and
takes `answer` from after it. A marker spans several tokens, so it is matched on the joined
token text, and the content and the tokens are cut by one rule: past the last `</think>` or
marker, whichever ends later. Three consequences, from the Opus review of PR #237:

- **Only a channel body before the marker counts as thinking**, an earlier `<|message|>`. A
  reply that is just the answer channel (`to=user<|message|>no`) did not think; counting
  the marker alone made the probe retry with the large cap and record "thinking on".
- **A marker the content shows but the tokens do not** (a server sending a special token's
  text empty) gives no reading, so the probe fails visibly rather than scoring the echo.
- **A token straddling the marker's end is dropped with its answer**: special tokens are
  atomic, and a dropped answer reads as none, never as a wrong one.

Found 2026-12-10 with `muse-glimmer-30b` in LM Studio; fixed 2026-12-11 from the
recorded reply shape with unit tests only, since the model was deleted and no live check was
possible.

## The job

`services/caption_check.py`, `job_type` `caption_check`, started by `POST /captioning/check`
(`CaptionCheckRequest`: a `CaptionCheckScope` — dataset, optional `image_ids`, `subfolder`,
`exclude_flags`, `min_aesthetic_score` — plus provider, model and the mode, `recheck_all` or
`answered_no`). `start_caption_check` is the one start path, for the route, the retry handler
and the 5b-4 action.

- **Who may run it.** Start-time validation uses `check_start_eligible` /
  `hard_eligibility_error`: it refuses (409) when `send_images` is off, when `logprobs_probe`
  or `vision_probe` has a stored **failure**, or when `vision_probe` is `capped_by_probe` at
  the current `max_image_px`. **Unchecked** models are accepted at start and auto-probed at
  Step 0 of the queued job via `services/model_probes.py::ensure_for_job` (emitting live
  progress status and respecting Stop cancellation) before any image is sent; if either probe
  fails or is inconclusive, the job fails cleanly without touching any image. Strict
  `eligibility_error` still runs after Step 0 and before **every** image mid-run, so a switch
  turned off or a probe cleared while the check runs halts it immediately, keeping verdicts
  already written.
- **Scope.** Captioned images (`caption_text != ""`) narrowed as captioning narrows a caption
  job (review-pass ruling 5, 2026-12-09): `subfolder` an exact match and ignored when
  `image_ids` is given, `min_aesthetic_score` (an unscored image drops out) and
  `image_scope.flag_exclusions` with ids or without. `image_ids` narrows it, held to the
  dataset, and an empty list is nothing: it never widens to the dataset, the trap
  `start_caption_job` has. **`_scope_query` is the one builder** for this, used by the start
  and by `POST /captioning/check/preview` (`preview_caption_check`: `captioned`,
  `needs_check`, `answered_no`), so a count shown before a start is what that start queues.
- **The mode** sits on top: by default what is missing or stale
  (`caption_match_clause("needs_check")`); every captioned image with `recheck_all`; with
  `answered_no`, only a current "no" (`caption_match_clause("no")`: a stale "no" is under
  `needs_check`), a scope of its own that the schema refuses beside `recheck_all`. Each
  image is read again just before its question, and one that is gone or uncaptioned by then
  is skipped; so is one already current, except under `recheck_all`, and under
  `answered_no` except when that current verdict is still "no" (a "yes" written since
  selection is left alone).
- **The image sent** passes `utils.contained_path` first, since its bytes leave the machine:
  an out-of-tree `file_path` fails with `OUT_OF_TREE_SEND_MSG`. `openai_compat_captioner.encode_data_url`
  encodes it (`open_rgb`, `Image.Resampling.LANCZOS` `thumbnail`, JPEG 90) at
  `image_side(provider)` — which returns `max(1, provider.max_image_px)` directly (Decision
  28, falling back to `MEASURED_SIDE = 768` only when unset/invalid) — in the default
  executor. `is_measured()` checks `side >= MEASURED_SIDE` (768), noting the measurement was
  taken at 768 px when sending larger.
- **Asking** goes through `services/yes_no_image.py`'s `ImageAsker`, shared with the
  look-for job ([look-for.md](look-for.md)), and under it `services/yes_no_call.py`, shared
  with the probe: the provider's slot (`llm_limiter`), one client for the whole job (M10
  T2). Thinking is off
  (`THINKING_OFF`, `CAP_OFF`) or on (no fields, `CAP_THINKING`) as the probe recorded, with
  initial `cap` and `retry_cap` (`cap * RETRY_CAP_FACTOR`) both clamped to `cfg.max_tokens`
  (Decision 28); a server that refuses the thinking-off fields with a 400 is asked without
  them for the rest of the job, but only once that plain request goes through: a 400 about
  one image (a caption past the context) must not turn the fields off for the rest. **No
  temperature is sent**, so the server's own setting for the model applies (the user's
  ruling of 2026-12-10, in decision 21's amendment of that day): the score is read from the
  answer's logprobs, which temperature does not move, and the measurement's fixed 0 only
  made a thinking model think greedily, which Qwen's own guidance warns loops. **An answer
  cut off is asked once more at `min(cap * RETRY_CAP_FACTOR, cfg.max_tokens)`** (ruling 10
  + Decision 28); if already at the provider's `max_tokens` ceiling or still cut off, it
  fails as `cut_off` and stays unchecked, so a re-run asks it. The verdict is "no" only for
  a negative log-odds; `caption_match_model` is `config_label`'s
  `"<model> · thinking off · <side>px"`, thinking on when the probe said so or the reply
  showed it.
- **The write is conditional** on the row's `updated_at` as read before the question. A row
  written while it was out (a caption edit, a pixel rewrite, but also a rating or a move) is
  left as it was and counted as `changed`; a re-run asks it. `updated_at`, not the hashes,
  because a pixel rewrite of an unchecked image NULLs a hash that was already NULL. The
  update bumps `updated_at` itself, which is what moves the health report's cache. The cost,
  shared with every caption job, is that `updated_at` is the image URLs' `?v=` cache-buster,
  so the gallery fetches each checked image's thumbnail again once; keeping `updated_at`
  would need `caption_match_at` in `_image_validator`, which would lose its covering index
  (M9 stage 11). On
  Windows' Python 3.12 the clock ticks every 15.6 ms, so a write in the same tick as the
  read can pass unseen.
- **Billing (M13 Phase 3 unified ledger):** records an `LlmUsage` row via
  `chat_runner.record_llm_usage` with `source="batch_job"` and `job_id` whenever a reply
  arrives or a sent non-4xx request fails on a billed provider (a refused 4xx call, or a
  failed call on a free provider, writes no row). Billed daily totals include caption checks
  (without enforcing a daily-budget hard stop on caption checks themselves), while
  `chat_runner.billed_used(chat_id=...)` keeps interactive chat budgets isolated to
  `source == "chat"`. `done_items` counts images, the progress unit (PM-008); `calls` in
  `result_data` counts requests, 0 to 3 an image.
- **Outcome.** A failed image never stops the job. `result_data` is `checked`, `yes`, `no`,
  `skipped`, `changed`, `calls`, `failed_count`, `failure_summary` (PM-023), the tallies
  `cut_off`, `rate_limited`, `timed_out`, `out_of_tree`, and up to 50 `failed` details. It is
  written **before** a Stop is honoured, so a cancelled check keeps its counts. A Stop while
  a request waits for its slot sends nothing and counts nothing (`SlotSkipped`), and still
  ends the job `cancelled`: when every call has already started, `InOrderCalls.stopped`
  stays False, so the job notes the skip itself. Captioning has the same gap and does not
  note it yet.
- **Retry** (`job_retry._retry_caption_check`) resumes and goes through the same start
  checks. A plain check needs nothing: what the stopped job answered is current. A re-check
  keeps `recheck_all` and sets `checked_before` to the stopped job's start, so only verdicts
  older than that are asked again; a retry of a retry keeps the first start (the user's
  ruling of 2026-12-07, after the review found that turning `recheck_all` off skipped every
  image the re-check had not reached). An `answered_no` retry does the same, since a "no"
  asked again by the stopped job is still a current "no".
- **The caption goes into the question as written**, outside `analyst_context.build_context`
  on purpose: a job sending one caption about one image, as captioning sends its prompt, not
  the analyst describing a dataset.
- **The frontend** refetches the gallery, the open image and the health report when one
  ends (`frontend/src/hooks/useTopBarJobEvents.ts`'s own branch); it is not an image-modifying job type.

## Tests

`test_logprobs_probe.py` (the switch, the probe's modes and refusals, `read_yes_no`) and
`test_caption_check.py` (the job: verdicts, scope, the cut-off retry, the thinking fields,
mid-check edits, the start and run-start checks, retry, the gate, failures, cancel).
