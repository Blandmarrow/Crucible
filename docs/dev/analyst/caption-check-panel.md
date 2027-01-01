# The caption check: the panel and the live check

**Status: living.**

The browser half of the caption check: `CaptioningPage`'s Check mode, its options and counts,
`CheckModelPicker` and `useCheckChoice`, the two other places a check starts, Settings → LLM
Providers' Send images box, the verdict on the image detail page, and the sort; then the live
check of 2026-12-08, the first real vision model through the real app. The storage, the stale
rule, the filter, the snapshots and the findings are in [caption-check.md](caption-check.md);
the probe and the job these screens drive are in [caption-check-job.md](caption-check-job.md).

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
  Check mode (review-pass step 4; the page's layout is `docs/dev/captioning/execution.md`
  § The page's two modes). It holds its own job state; the page hands it the selection and
  the "Which images" filters, which both modes share (the user's ruling of 2026-12-09).
  Its provider and model come from `CheckModelPicker` and the `useCheckChoice` hook, below.
- **Its four options** map onto the start's modes: *Unchecked or changed* is the default
  `needs_check`; *Selected* sends `image_ids`, and `recheck_all` only when its Ask again box is
  ticked, as the gallery dialog does (the user's ruling of 2026-12-09). An edited caption's
  answer is stale, so it is asked either way; Ask again only repeats a question, which on a
  billed provider is a paid call. *Answered "no"* is `answered_no`; *Re-check all* is `recheck_all`.
  The subfolder goes with every option but Selected; the score floor and skip flags with
  all four. The choice is `CAPTION_CHECK_SCOPE_KEY`, per browser.
- **The counts** are two `POST /captioning/check/preview` calls with the filters, debounced:
  one over the dataset (`needs_check`, `answered_no`, `captioned` count three options) and
  one over the selection (its `needs_check`, or `captioned` with Ask again). Both are keyed under `["caption-counts", datasetId]`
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
  `ModelPicker`, and the passed ones show as buttons. `LogprobsCheck` and `VisionCheck` (wrappers over the
  shared `ProbeCheck`, as `ToolCheck` is, [images.md](images.md) § The
  vision check) check the model; Start is disabled only for a stored failure or 256 px cap
  (`canRun` in `useCheckChoice`, while `ready` marks models that already passed both checks
  and `autoCheckNotice` notes that an unchecked model will auto-probe at Step 0). The last provider and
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
  reads the saved caption, and with no remembered runnable model (`!remembered || !canRun`,
  or on a 409) it opens the
  Captioning page instead of guessing a provider to send the image to. It sets
  `CAPTIONING_MODE_KEY` to `check` first, so the page opens in Check mode; a pane has no
  URL to carry the mode in.
- **Settings → LLM Providers** has the Send images box and, on each row that sends images, a
  `LogprobsCheck` for the default model, with `OtherModelsChecked` under it listing the
  models checked from this panel's picker ([images.md](images.md) § The vision check, its
  last bullet). The form sends `send_images` only once ticked or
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

### Temperature, 2026-12-10

A scripted check for the ruling that the call sends no temperature
([caption-check-job.md](caption-check-job.md) § The job), on the same Strata model: 24 of
`test2`'s images, eight with swapped captions, each asked with temperature 0 and with none,
thinking off and on.

- **Thinking off**: every log-odds identical to two decimals both ways (−13.9 to +7.1), so
  Strata reads logprobs before temperature applies and the score does not depend on it.
- **Thinking on**: 24 of 24 right both ways, no answer cut off, 110 and 124 thinking tokens at
  the median (262 and 248 at most). The log-odds moved by up to 4.8 (median 1.9), as the
  thinking differed, with no verdict flipped.
- So this sample showed no harm from temperature 0 either: thinking this short gives a loop no
  room. The change removes the risk for long thinking rather than fixing a failure seen here;
  the cut-offs the measurement saw were Qwen 3.8 27B in LM Studio
  ([caption-agreement.md](caption-agreement.md)).

## Tests

`test_caption_check_options.py` (the options route, `is_measured`, the shared warnings, the
verdict on `ImageOut`) and the e2e journey `frontend/e2e/caption-check.spec.ts`.
