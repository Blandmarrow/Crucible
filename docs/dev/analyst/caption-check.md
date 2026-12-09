# The caption check

**Status: living.**

Phase 5b of M12: a vision model is asked "does this image show: {caption}?", and the
probability of "yes" against "no" in its token logprobs becomes the verdict. This file covers
what 5b-1 to 5b-3 built: where a verdict is stored, how it goes stale, how it survives
snapshots and copies, the filter and sort, which providers may receive images and pass the
logprobs probe, the job that asks, the two health findings, and the UI that runs and shows
it, then 5b-5's live check with a real model. Why VQAScore and which model is recommended are in
[caption-agreement.md](caption-agreement.md); the user's rulings, numbered as the code cites them, are
[decision 21's phase 5 amendment](../decisions/21-dataset-analyst.md). The chat action that
runs it, `check_captions` (5b-4), is in [action-kinds.md](action-kinds.md#check_captions).

## Storage

Five nullable columns on `Image`, all NULL until a check runs:

| Column | Holds |
|---|---|
| `caption_match_verdict` | `yes` or `no`, from the log-odds' sign |
| `caption_match_logodds` | log P(yes) − log P(no), the sort key |
| `caption_match_model` | the configuration asked: model, thinking off or on, image side |
| `caption_match_hash` | `caption_hash` of the caption **as sent** |
| `caption_match_at` | when it was answered |

**None is named `*_score`, on purpose.** `utils.score_columns` is suffix-derived, and it feeds
the quality job's `scores_stale` clear predicate: a column the quality job cannot refresh
would make the bit impossible to clear. It would also enrol them in the score guards of
`test_video_lineage_mirrors.py`.

`Image.caption_hash` is `utils.caption_hash(caption_text)`, a 16-hex sha256 of the raw text,
kept by the same `caption_text` set-listener as `caption_token_count` (hash first, since it
cannot fail). Migration `c7e5b2a9d4f1` backfills it in Python with no skip-on-failure, unlike
the token count's. A Core `update(Image)` writing `caption_text` would skip the listener; none
exists, and `backend/tests/test_caption_match.py` has an AST guard that fails CI on one (blind
only to a `**spread` built elsewhere).

## Stale is a comparison, never a flag

A verdict is stale when `caption_match_hash IS NOT caption_hash` (null-safe). Two things make
it so, and nothing has to remember to:

- **A caption edit** changes `caption_hash` through the listener. Editing the caption back
  makes the verdict current again, which is correct: it judged that text.
- **A pixel rewrite** NULLs `caption_match_hash` in `utils.record_in_place`, the single writer
  every in-place rewrite already goes through (PM-010's AST guard). The verdict stays on show.

The job stores the hash of the caption it sent, and drops an answer whose row was written
while the question was out (§ The job), so a mid-check edit never gets a verdict it was not
asked about.

## The filter and the sort

`caption_match` is one more `ImageFilterParams` field, a plain `str` checked by
`utils.caption_match_clause`, which raises the 400 for an unknown value so all three image
endpoints refuse it identically (the `label_match` pattern). The clause is the **one
expression** the health counts share, so a finding's count and its gallery agree.
Every value requires a caption (`caption_text != ""`, the `captioned` filter's own test):

| Value | Selects |
|---|---|
| `no` | a **current** "no": a stale "no" is not one (the user's ruling of 2026-12-07) |
| `unchecked` | no verdict |
| `stale` | a verdict whose hash no longer matches |
| `needs_check` | unchecked or stale |

`FilterSpec` carries it as a `Literal`, the analyst tools' `_FILTER_SCHEMA` as an enum, and
`filterLink.ts` as the `captionMatch` Kind. Sorting by `caption_match_logodds` is nulls-last
in both directions and unindexed (`test_image_sort_plan.py`'s `UNINDEXED`), a triage sort
like the frame-lineage ones; ascending puts the likeliest mismatches first.

## Snapshots and rebuild paths

`VersionImageState.caption_match` mirrors the five columns as one JSON dict
(`version_service.caption_match_mirror`): `{}` for unchecked, else `{verdict, logodds, model,
hash, at}`. It is nullable with no default, as `detections` is: NULL means "not recorded" (a
snapshot from before the column), and a restore leaves that image's verdict alone. The five
columns sit in `NOT_MIRRORED` naming this mirror; `caption_hash` sits beside
`caption_token_count`, since a restore re-derives it.

- **Restore** writes the mirror back after `caption_text`, through `caption_match_columns`.
  A NULL mirror leaves the verdict, which then reads as stale if the restore changed the
  caption; if it wrote other pixels, `_forget_unrecorded_verdict` NULLs the hash beside
  `clear_embeddings`, as `record_in_place` would.
- **The five columns are `_PIXEL_QUALIFIERS`**, so a restore whose file write failed puts
  the pre-restore verdict back with the pixels it describes (PM-032's class). The caption
  keeps the snapshot's text, so a verdict for the other caption reads as stale.
- **The diff** compares verdict, model and log-odds, only when both sides recorded them, and
  sends summary strings (`"no -2.31 · <model>"`, `"unchecked"`) that `DiffModal`'s generic row
  renders. The hash and the time are mirrored, not diffed: a re-check with the same answer,
  or a caption edit, changes them without changing the judgement.
- **Copies carry them**, since pixels and caption travel together: `duplicate_dataset`'s
  on-disk branch and `batch_copy_dataset` copy the columns, its snapshot branch unpacks the
  mirror. Derivatives (crop, upscale, LUT, detection crop, inpaint) do not.

`backend/tests/test_caption_match_snapshot.py` holds the structural guard over these sites
and the behavioural tests.

## Which providers may receive images

`openai_providers.send_images` is the per-provider switch of ruling 6: NULL follows the URL,
on for a local server and off for a remote one (`not _is_remote`), and it resets to NULL when
the provider's server changes, unless the same edit sets it. `provider_sends_images(row)` reads
it. The caption check runs only on providers with it on. It stays apart from
`analyst_privacy`, whose `images` category remains reserved: moving it there would change four
chat code paths, and that column's defaults key on `billed`, not on remoteness. It does
**not** govern captioning, which sends images to whatever provider the user picks, as before.

## The logprobs probe

`POST /providers/{id}/probe-logprobs` (`backend/services/logprobs_probe.py`) asks one model one
question about a small image it draws itself and stores
`openai_providers.logprobs_probe[model] = {ok, checked_at, detail, thinking}`, copying the
tool-call probe's rules (`tools.md` § The probe): the double-click guard, the billed budget
check, one deadline, nothing stored when inconclusive, nothing stored if the server changed
meanwhile, and the column cleared with `tools_probe`. Two things differ:

- **It refuses (409) unless `provider_sends_images`**, since the probe itself sends an image.
- **Thinking.** It asks with thinking off first (`reasoning_effort: "none"` and
  `chat_template_kwargs.enable_thinking: false`, cap 8 tokens), without that body if the
  server rejects it, and with room to think (cap 4096) when the reply is cut off or shows
  thinking; `thinking` records which mode answered. The measurement found models that ignore
  every off switch (`caption-agreement.md`).

`backend/ml/yes_no_logprobs.py` holds the question and the read, ported from the harness's
`vqa_ask` for the probe and 5b-2's job to share: it drops tokens up to the last `</think>`,
takes the first yes/no token, and sums yes and no over its `top_logprobs`. When one side is
missing from the top 20, its probability is bounded by the smallest one listed for another
token, so the log-odds stays finite. Never by the listed side itself: a server that lists
only the sampled token would score every answer 0, so that is no reading, and the probe
fails. A call refused with a 4xx is not charged to a billed budget. The fake LLM (`backend/tests/fake_llm.py`) answers "yes" with logprobs
whenever a request asks for them.

## The job

`services/caption_check.py`, `job_type` `caption_check`, started by `POST /captioning/check`
(`CaptionCheckRequest`: a `CaptionCheckScope` — dataset, optional `image_ids`, `subfolder`,
`exclude_flags`, `min_aesthetic_score` — plus provider, model and the mode, `recheck_all` or
`answered_no`). `start_caption_check` is the one start path, for the route, the retry handler
and the 5b-4 action.

- **Who may run it.** `eligibility_error`: the provider's send-images switch is on and the
  model passed the logprobs probe. The start refuses otherwise (409), and the job checks
  **again when it starts running**: the queue is one at a time, and a URL change made while
  it waited resets the switch and clears the probe. A job that fails this sends nothing.
  Each image's question reads the provider again too, so a switch turned off or a probe
  cleared **during** the check stops it: no new question goes out, the job fails saying
  why, and the images it reached keep their verdicts.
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
  an out-of-tree `file_path` fails with `OUT_OF_TREE_SEND_MSG`. Captioning has no such gate
  today. `openai_compat_captioner.encode_data_url` makes it exactly as the measurement did
  (`open_rgb`, `thumbnail`, JPEG 90), long side `MEASURED_SIDE` (768) or the provider's
  `max_image_px` when smaller, in the default executor.
- **Asking** goes through `services/yes_no_call.py`, shared with the probe: the provider's
  slot (`llm_limiter`), one client for the whole job (M10 T2). Thinking is off
  (`THINKING_OFF`, `CAP_OFF`) or on (no fields, `CAP_THINKING`) as the probe recorded; a
  server that refuses the thinking-off fields with a 400 is asked without them for the rest
  of the job, but only once that plain request goes through: a 400 about one image (a
  caption past the context) must not turn the fields off for the rest. **An answer cut off
  is asked once more at `RETRY_CAP_FACTOR` (4) times the cap** (ruling 10); still cut off, it fails as `cut_off` and stays unchecked, so a re-run
  asks it. The verdict is "no" only for a negative log-odds; `caption_match_model` is
  `config_label`'s `"<model> · thinking off · 768px"`, thinking on when the probe said so or
  the reply showed it.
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
- **Billing works like captioning** (the user's ruling of 2026-12-07): no token budget and no
  `llm_usage` rows. `done_items` counts images, the progress unit (PM-008); `calls` in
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
  ends (`TopBar.tsx`'s own branch); it is not an image-modifying job type.

## The findings

`caption_mismatch` (warn, "Captions that may not match their images", the `no` filter) and
`captions_unchecked` (info, `needs_check`), both fixed on the Captioning page. Both are
absent until the dataset has any verdict, stale or not, since there is no run table to ask:
`health.md` § the catalogue.

## The panel

5b-3, with three rulings of the user's of 2026-12-08 that changed the plan: the logprobs check
runs from the panel as well as Settings, the verdict shows on the image detail page, and the
estimate is a count before the start and a time left while running.

- **`GET /captioning/check/options`** is `caption_check.check_options`, which the
  `check_captions` action builds its card choice from. It lists the providers with `provider_sends_images`, by
  name, each with its `logprobs_entries` (passed first, then measured, then by name), the
  image `side` it sends, and the warning from `caption_setup.provider_warning`. That function
  is also the one behind `analyst_actions._option_warning`, so the card and the panel cannot
  word a warning differently. `images_off` counts the providers left out, so an empty
  panel can say why.
- **`measured`** is `caption_check.is_measured`: the `MEASURED` table (Gemma 4 31B, thinking
  off) matched on the model name with every separator dropped, the probe's `thinking`, and
  the side being `MEASURED_SIDE`. A heuristic, since servers spell one model many ways; it
  marks a recommendation and decides nothing.
- **`CheckCaptionsMode`** (`frontend/src/components/captioning/`) is `CaptioningPage`'s
  Check mode (review-pass step 4; the page's layout is `docs/dev/captioning/jobs.md`
  § The page's two modes). It holds its own job state; the page hands it the selection and
  the "Which images" filters, which both modes share (the user's ruling of 2026-12-09).
  Its provider and model come from `CheckModelPicker` and the `useCheckChoice` hook, below.
- **Its four options** map onto the start's modes: *Unchecked or changed* is the default
  `needs_check`; *Selected* sends `image_ids` with `recheck_all`, so every selected caption
  is asked, answered or not (the user's ruling of 2026-12-09, unlike the gallery dialog,
  whose box starts off); *Answered "no"* is `answered_no`; *Re-check all* is `recheck_all`.
  The subfolder goes with every option but Selected; the score floor and skip flags with
  all four. The choice is `CAPTION_CHECK_SCOPE_KEY`, per browser.
- **The counts** are two `POST /captioning/check/preview` calls with the filters, debounced:
  one over the dataset (`needs_check`, `answered_no`, `captioned` count three options) and
  one over the selection (its `captioned`). Both are keyed under `["caption-counts", datasetId]`
  rather than `["images", datasetId]`, which a running caption job invalidates per image; a
  check's end and a followed caption job's end recount them.
  The time left is the job's own rate since the first running event the panel saw, read in a
  `useJobStore.subscribe` callback. The job row (`GET /jobs/{id}`) gives the tallies, which
  SSE does not carry, and stands in for the status once `jobStore` drops a finished job
  after its five minutes; it is fetched on the server's terminal event, never on Stop's
  optimistic one, when the row still says running. A row with no `checked` key (failed
  before it asked anything) shows no tallies. The mode is keyed on the dataset, since a
  pane switches dataset without a remount. Its "Last run" line is the newest finished
  `caption_check` job of the dataset, from `GET /jobs/?dataset_id=…&job_type=…`.
- **`CheckModelPicker` and `useCheckChoice`** (`frontend/src/hooks/`) are shared by the panel
  and the two entry points below. Any model of a listed provider can be typed into
  `ModelPicker`, and the passed ones show as buttons. `LogprobsCheck` (`ToolCheck`'s twin,
  kept apart) checks the model; Start is disabled until it passed. The last provider and
  model are `CAPTION_CHECK_CHOICE_KEY` in this browser, owned by the hook; a remembered
  provider no longer listed falls to the first, and `remembered` says whether the choice was
  saved rather than fallen back to. Every instance reloads the key when another saves it (a
  same-tab window event, and `storage` for other tabs), since a button in one pane must not
  keep sending images to the provider just switched away from in the other.
- **Two more places start a check** (review-pass ruling 5, 2026-12-09). The gallery's
  selection toolbar opens `CheckCaptionsDialog`, over the selected ids of the pane's own
  dataset (as Caption and Score take theirs): the remembered model with a Change that opens
  `CheckModelPicker`, the preview's counts, and a box that asks again about the selected
  captions with a current answer (`recheck_all`). On `ImageDetailPage`, `CaptionCheckButton`
  sits beside `CaptionCheckLine` and asks about the one image with `recheck_all`, tracking
  its job with `useJobSSE`. At the job's end it reads the row once to toast a failure (a
  failed job, or the one image failing inside a completed one) and lets the job id go: kept,
  it would read as running again once `jobStore` drops the finished job after five minutes. It is disabled while the caption draft is unsaved, since the job
  reads the saved caption, and with no remembered, passed model (or on a 409) it opens the
  Captioning page instead of guessing a provider to send the image to. It sets
  `CAPTIONING_MODE_KEY` to `check` first, so the page opens in Check mode; a pane has no
  URL to carry the mode in.
- **Settings → LLM Providers** has the Send images box and, on each row that sends images, a
  `LogprobsCheck` for the default model. The form sends `send_images` only once ticked or
  unticked, since sending the stored value back would keep it through the URL change that
  resets it; untouched, the box shows what the server will do.
- **`ImageOut`** carries the four verdict columns and a computed `caption_match_stale` (the
  two hashes are read for it and never sent; like the clause, it needs a caption), shown by
  `CaptionCheckLine` under the caption editor. Every caption write on `ImageDetailPage`
  invalidates `["image", id]` (in `settleCaptionWrite`, and in Merge redundant tags), so the
  line turns stale on save. `ImageListItem` carries none: no gallery badge.
- **The sort** is "Caption match ↑", appended to `SORT_OPTIONS`.

## The live check

Run on 2026-12-08 for 5b-5, the first real vision model through the real app: a throwaway
instance (the `run-app` skill's), the built frontend driven by a headless browser, and a
local Strata server with Qwen 4 35B-A3B (`qwen4-35b-a3b-ud-q4_k_xl`, unmeasured). The data
was 60 of `test2`'s images with their captions, three scenery and three character captions
swapped between each other.

- **The probe** passed in 0.6 s with thinking off, from Settings' route and again from the
  panel. Send images was on without being ticked (a local URL).
- **The check** asked 60 questions in 66 s, about 1.1 s each, and found 54 yes and 6 no:
  exactly the six swapped captions, at log-odds −9.1 to −12.8, against +1.2 for the lowest
  "yes". It is a small sample, and no reason to recommend the model. A re-check of the same
  images ran about five times faster, the server presumably reusing its work.
- **The panel** counted 60 before the start and gave a time left that fell steadily; the
  tallies matched the job row. The `caption_mismatch` finding's gallery link opened exactly
  the six, **Caption match ↑** put them first, and the detail page read "Caption check: no
  (−12.72) · qwen4-35b-a3b-ud-q4_k_xl · thinking off · 768px".
- **Staleness**: a caption edit and a replace-mode crop each turned a verdict stale, and
  `captions_unchecked` counted 2.
- **Stop and retry**: a re-check stopped at 18 of 60 kept its 18 answers, and its retry
  asked the other 42, `recheck_all` and `checked_before` carried over.
- **The action**: asked in plain words, the model proposed `check_captions
  captions_unchecked`; the card started on Qwen 4's configuration ("Made 58 current
  verdicts"). On a new database versioning is off, so Confirm stayed disabled with the card
  saying why; with it on, the snapshot came first and the card ended "Check finished. All 2
  captions match."
- **Send images off**: the options listed no provider (`images_off` 1), the panel and the
  card said where to turn it on, Confirm stayed disabled, and `POST /captioning/check`
  answered 409.

No page error, console error or server traceback in any of it, and nothing needed a fix.

## Tests

`test_caption_match.py` (hash, listener, staleness, the four filter values, the 400, the sort,
the AST guard), `test_caption_match_snapshot.py` (snapshot, restore, the failed write, the diff,
the rebuild paths), `test_logprobs_probe.py` (the switch, the probe's modes and refusals,
`read_yes_no`), `test_caption_check.py` (the job: verdicts, scope, the cut-off retry, the
thinking fields, mid-check edits, the start and run-start checks, retry, the gate, failures,
cancel), `test_health_findings.py` (the two findings), `test_caption_check_options.py` (the
options route, `is_measured`, the shared warnings, the verdict on `ImageOut`) and the e2e
journey `frontend/e2e/caption-check.spec.ts`.
