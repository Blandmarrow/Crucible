# Look for X

**Status: living.**

Batch G of M12: a vision model is asked "does this image show: {phrase}?" about every image
in a scope, and the answers are kept with the run. The design is the user's, as rulings 13
to 19 of [decision 21's batch G amendment](../decisions/21-dataset-analyst-followup-actions.md):
a trial first, an optional "not this", a label only on request, two entry points sharing one
service. What G1 measured, and why CLIP orders the queue but never cuts it, is
[look-for-measurement.md](look-for-measurement.md). The question, its read and the logprobs
probe are the caption check's ([caption-check-job.md](caption-check-job.md)).

G2a built the backend, G2b the gallery's dialog and G2c the chat action, all described
here; G2d adds the trials and the live check (`docs/dev/roadmap.md` under M12). The user's
guide is `docs/look-for.md`.

## Storage

Two tables, `backend/models/look_for.py`:

| Table | Holds |
|---|---|
| `look_for_runs` | One run: the dataset (cascade), the phrase and "not this" (64 characters each, the chat's quoted argument), the provider (SET NULL) and model, `config` (the caption check's `config_label`), the scope as given, `trial_size` (0 for a run started on every image), `ordered`, the action that started it, `last_job_id` |
| `look_for_results` | One row per image in the run, written when the run is made: `rank` in the run's order, `clip_score`, and once asked `answer` (`yes`, `no` or `failed`), `logodds` and `answered_at` |

- **A run pins its images and their order when it is made**, as an action pins its scope.
  Images added to the dataset later are not in it; rewording makes a new run.
- **No foreign key to the image**, as `chat_refs`. Every read joins `images` on the run's
  dataset, so a deleted or moved image drops out, and one a restore brings back counts again.
- **Not mirrored on `VersionImageState`** (ruling 19). CLAUDE.md's rule for join tables is
  about rows that are image data, such as labels and detections. A run's answers record what
  the run found, as a job's `result_data` does, so a restore neither reads nor writes them and
  no mirror guard lists them.
- **No staleness yet.** A pixel edit after an answer leaves the answer as it was;
  `answered_at` is there for when that changes.

## The order

`look_for_service.order_rows` ranks the images that have a stored CLIP vector by their
cosine with the phrase's vector, best first, ties by id. The rest follow in a shuffle fixed
by the run's id (a hash of run and image id), so a trial of an unordered run is still a fair
sample (ruling 18). The phrase is encoded bare: G1 found "a photo of …" no better (both
capture a mean 67% of the matches in the top 20%).

- **CLIP is loaded only when it can help**: torch and open_clip installed
  (`clip_available`) and at least one image in scope with a vector. Otherwise the run is
  simply unordered, and so is one whose encode fails (logged, never a refusal).
- **`ml/clip_text.encode_text`** uses the `aesthetic` registry entry's CLIP ViT-L/14, the
  model that wrote the stored vectors, on the GPU thread under a lease. **It unloads the
  model again if it was the one that loaded it**, so CLIP does not sit beside the vision
  model through the run; a model that was resident already stays (ruling 18). Two starts
  at once share one load, and the last encode out unloads it. When
  `ThresholdSettings.clip_text_on_cpu` is enabled, `encode_text(..., on_cpu=True)` runs
  QuickGELU CLIP ViT-L/14 on CPU instead (0 VRAM, never touching CUDA or `model_manager`).
- The encode runs in the start request, before the run exists, so an uncached phrase waits
  for CLIP to load. `clip_text` caches encoded phrases in memory (`PHRASE_CACHE_MAX = 2048`,
  keyed by `(device, phrase)`), so a phrase already in the cache loads nothing.

## The job

`look_for` jobs come from `queue_answers`, which asks the run's rows with no answer or a
failed one, within a `limit` on the rank: the trial's size for the trial, none for "Run the
rest". Its config is `{look_for_run_id, phase, limit}`, **never `run_id`**, which
`job_retry` reads as an automated ComfyUI run and refuses.

- **Eligibility is the caption check's**: start and queue use `caption_check.check_start_eligible`
  (Send images on and no stored logprobs/vision failure or `capped_by_probe`, allowing unchecked
  models to start and auto-probe at Step 0 via `model_probes.ensure_for_job`). The strict
  `caption_check.eligibility_error` (requiring both probes passed and uncapped) runs after
  Step 0 and before each image; a provider that changes mid-run halts it, and the images it
  reached keep their answers.
- **Asking is `services/yes_no_image.py`'s `ImageAsker`**, shared with the caption check:
  thinking as the probe found it, the thinking-off fields dropped for a server that refuses
  them, initial and `RETRY_CAP_FACTOR` cut-off retry caps clamped to `cfg.max_tokens`
  (Decision 28). The image is sent via `caption_check.image_side(row)` (`provider.max_image_px`
  directly, `contained_path` first). `_run_job()` refreshes `LookForRun.config` whenever the
  live `side` or `thinking` setting differs on start/resume ("Run the rest") or when a
  reply's `answer.thought` reveals thinking mid-run.
- **The question** is `yes_no_logprobs.look_for_question`: word for word the question G1
  measured when "not this" is empty, and `LOOK_FOR_EXCLUDE`, one sentence more ("Do not
  count {exclude}."), when it is not, which G2d checks (ruling 14). The phrase goes in as written, outside
  `build_context`, as the caption check's caption does.
- **A yes must lean yes**: `answer_of` is "yes" only for a positive log-odds. The caption
  check's rule is the mirror image, since a mismatch there must lean no.
- **A failure is stored as `failed`** and asked again by "Run the rest". A stop keeps every
  answer written so far; the counts land in `result_data` before the cancel is honoured.
- **One job per run at a time**: a queue, a "Run the rest" or a delete while a job of the
  run is pending or running is a 409. That check comes before the job's commit, so two
  requests at once can both pass it; the job therefore re-reads each row before asking and
  skips one answered since it was queued, so the second job pays for nothing.
- **Retry** (`job_retry._retry_look_for`) asks the stopped job's unasked rows within its own
  limit, so a stopped trial stays a trial.
- **Billing (M13 Phase 3 unified ledger):** records an `LlmUsage` row via
  `chat_runner.record_llm_usage` with `source="batch_job"` and `job_id` whenever a reply
  arrives or a sent non-4xx request fails on a billed provider (a refused 4xx call, or a
  failed call on a free provider, writes no row), counting toward daily billed totals
  (without stopping the Look for run itself) while `chat_runner.billed_used(chat_id=...)`
  keeps interactive chat budgets isolated to `source == "chat"`.

## The routes

`backend/routers/look_for.py`, under `/api/v1/look-for`:

| Route | Does |
|---|---|
| `POST /preview` | The scope's image count, how many have a vector, and `clip_available` |
| `POST /runs` | Makes a run and queues its trial; `trial_size` 0, or one at least the scope's size, asks every image |
| `GET /runs?dataset_id=` | The dataset's 20 newest runs, with counts |
| `GET /runs/{id}` | One run: counts (`unasked` includes the failures), `running`, and up to 24 yes ids in the run's order |
| `POST /runs/{id}/rest` | Queues the unasked and failed rows |
| `DELETE /runs/{id}` | Deletes the run and its answers |
| `POST /runs/{id}/label` | Puts a label on the yeses, creating it by name when none matches (case-insensitively), through `label_service.assign` and its busy guard. No Undo, as the labels modal has none (ruling 16) |

A scope is the dataset, or the ids given within it: ids of another dataset are dropped, and
an empty list is nothing. The phrase is one line, trimmed, at most 64 characters, with no
double quote, since the question quotes it.

## The gallery filter

`look_for_run` and `look_for_answer` (`yes` by default, or `no`) on `ImageFilterParams`,
built by `look_for_service.answer_filter` as a correlated EXISTS, so `/images/`,
`/images/count` and `/images/ids` agree. The clause ties the run to the image's dataset, as
every other read does, so an image moved to another dataset leaves the run. A bad `look_for_answer`, or one without
`look_for_run`, is a 400 from the shared builder. Both keys are on `FilterSpec` and in
`filterLink.ts`, so a run's matches open as a gallery link. **A model may not send them**:
`ToolFilter` refuses both, since a run is named by the filter number the chat gives it
(G2c), never by its id.

## The gallery dialog

`frontend/src/components/gallery/LookForDialog.tsx`, opened by the gallery toolbar's
**Look for…** (`frontend/src/components/gallery/GalleryActionButtons.tsx`, `look-for-btn`); the API wrappers and query keys are
`frontend/src/api/lookFor.ts`.

- **The scope** is the selection in this dataset, else the whole dataset when no filter is
  set (`image_ids` null, so the server reads the dataset itself; a `subfolder` of `""` is
  the (root) folder, a filter, not its absence), else the filters' ids from
  `GET /images/ids`. Past its 20,000 cap the dialog refuses and asks for a narrower filter,
  rather than running on a truncated list.
- **The model choice is the caption check's** (`useCheckChoice`, `CheckModelPicker`), so
  one remembered choice serves both; Start is enabled (`canRun`) for any model without a
  stored failure or 256 px cap (unchecked models auto-probe at Step 0).
- **The views**: the form (phrase, "Not this", the model, the scope's counts and the
  no-vector note, the billed warning, **Try on 25** or **Run on all N**, and Recent runs),
  then one run (`RunView`: progress through `useJobSSE` and the job store, as Check mode
  does; the counts and the first 24 yeses; Reword, Run the rest, Open in gallery or the
  noes, Add as label, Delete run). Reword returns to the form with both fields kept.
- **The buttons wait for the server**, not only the job store: a Stop marks the job
  cancelled at once, but the server finishes the image in hand and refuses another job or a
  delete until then, so they also wait on the run's `running`, which TopBar refetches on the
  job's real end. Deleting a run refetches the gallery too, which a chip on that run may show.
- **Open in gallery** closes the dialog and navigates the pane with a `?filter=` link,
  `{look_for_run, look_for_answer}`, labelled `Found "…"` or `Not "…"`.
- **Add as label** takes a typed name with the existing labels as suggestions, since the
  route creates one by name; `LabelCheckList` only picks existing labels.
- **The query keys are under `look-for`**, not `images`, so an image job's end does not
  refetch a preview. A `look_for` job's end invalidates `["images", dataset]` and
  `["look-for", dataset]` in `frontend/src/hooks/useTopBarJobEvents.ts`, beside the caption check's block; it is not in
  `IMAGE_MODIFYING_JOB_TYPES`, since no image column changes.
- **The e2e journey** is `frontend/e2e/look-for.spec.ts`. It looks for a bare colour, which
  the fake LLM answers by the image's centre pixel (`docs/dev/backend-tests.md`), over
  solid-colour PNGs the spec draws itself.

## The chat action

`look_for` in `backend/services/analyst_actions/registry.py` (handler in
`vision_actions.py`, ruling 16): the line is
`look_for "phrase" "not this" <scope>`, the second quoted argument optional, and the
scope a filter, image numbers or `all`, never a finding (ruling 17).

- **It starts the dialog's run**: `_look_for_execute` builds the same `LookForRequest` and
  calls `look_for_service.start_run` on exactly the ids the card showed, with
  `chat_action_id` set. **Every job of such a run carries `analyst_action_id`**, "Run the
  rest" included (`queue_answers` adds it from `chat_action_id`), so `_in_flight` sees the
  work as the action's for as long as any of it runs. Done once the job is queued; the result carries `look_for_run_id`
  and `look_for_job_id`.
- **The card's choices**: the model, from the caption check's options (`_check_options`:
  Send images on, verified models — both logprobs and vision passed and not `capped_by_probe` —
  first, falling back to unchecked non-failed models when none is verified so fresh providers
  work on first use), the measured configuration first; and, past
  25 images, **Try on 25** (the default) or **All N at once**. Its notes give the question
  word for word, the "not this" sentence included. The detail pins `options_key` (checked on
  confirm) and per-option `option_pins` (checked at execute time via `_validate_confirmed_pick`,
  letting a picked unchecked model finish passing before execution while still blocking
  provider-setting drift); the scope is pinned by `scope_key` as every scoped action's is.
- **No snapshot and no Undo** (`snapshot="never"`, `changes_images=False`): no image
  changes, and the card says so ("No snapshot: it changes no image") rather than blaming
  the snapshot setting. **No privacy category
  is needed** beyond the numbers that offer any action: the images go to the vision model
  the user picks on the card, as `check_captions`' do, not to the chat's model.
- **What the model sees**: `backend/services/analyst_context/activity_sections.py::_look_for_lines` lists the chat's runs, newest
  first and at most ten, in the numbers section, each with its counts and both its yeses
  (`number_filter` on `{look_for_run}`) and its noes (`number_filter` on
  `{look_for_run, look_for_answer: "no"}`, Decision 25 Step 5) as filter numbers, so
  `add_label` or `count_images(filter_number=...)` can act on or narrow either set. A run is the chat's only when a `look_for` row of this chat names it
  in its result: `chat_action_id` has no foreign key, and SQLite reuses a deleted chat's
  highest action ids. **The context preview writes nothing**: it peeks at the number the
  send would give (`analyst_refs.peek_filter`, `build_context(assign_numbers=False)`), since
  it never commits and an insert there could lose a race with a reply's tool loop. The phrase and "not this" go through `_clean`. The model cannot name
  a run itself: `ToolFilter` refuses the keys.
- **The chip** for that filter names the phrase: `analyst_refs.chat_refs` passes the runs'
  phrases to `describe_filter` (`run_phrases`); the tool result's words do not need it.
- **The card** (`ActionList.tsx`'s `LookForRunLine`) follows the run's newest job with
  `LOOKING` words ("2 of 3 answered yes"), then shows its counts with **Open in gallery**
  (beside the chat) and **Run the rest**. TopBar's refetch of `["look-for", dataset]` on
  the job's end refreshes it.
- **The e2e step** is `frontend/e2e/chat-look-for-action.spec.ts`, on the fake LLM's
  `[[fake:look-for-action]]` reply (`look_for "red" all`).
- **The prompt's lines came from G2d's trials** (`trial-runs-m12.md` § Batch G, look for): the
  card asks for the model, so the model never asks; the hint's example names a look-alike as
  the "not this".

## The live check (G2d)

On 2026-12-15, a throwaway instance (its own database and data folder, port 8302) with Gemma
4 31B in LM Studio as both the vision and the chat model, on 30 `test2` frames copied from
production, the 15 G1's Gemma had answered yes to "glowing magic effects" and 15 it had
answered no:

- the logprobs probe passed in 0.8 s, thinking off;
- a trial asked 25 images in 8 s, "Run the rest" the other 5, and the run's 15 yeses were
  G1's 15; the gallery filter counted 15;
- with "glowing eyes or glasses" as "not this", 10 yes, and labelling them made the label
  and tagged all 10;
- asked in the chat to find the effects without glowing eyes or glasses, the model wrote
  `look_for "glowing magic effects" "glowing eyes or glasses" all`; the card defaulted to
  Try on 25 with no snapshot, the run answered, and the next reply cited its yeses as
  `[[filter:1]]`;
- the dialog's form and run views were looked at in a browser on that instance.

The run view's subtitle no longer falls back to "a scope" for a run made with no scope
words (only one made by hand through the API has none).
