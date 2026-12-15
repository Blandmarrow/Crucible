# Look for X

**Status: living.**

Batch G of M12: a vision model is asked "does this image show: {phrase}?" about every image
in a scope, and the answers are kept with the run. The design is the user's, as rulings 13
to 19 of [decision 21's batch G amendment](../decisions/21-dataset-analyst-followup-actions.md):
a trial first, an optional "not this", a label only on request, two entry points sharing one
service. What G1 measured, and why CLIP orders the queue but never cuts it, is
[look-for-measurement.md](look-for-measurement.md). The question, its read and the logprobs
probe are the caption check's ([caption-check-job.md](caption-check-job.md)).

G2a built the backend described here. G2b adds the gallery's dialog, G2c the chat action
and G2d the trials and the live check (`docs/dev/roadmap.md` under M12).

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
  at once share one load, and the last encode out unloads it.
- The encode runs in the start request, before the run exists, so a first start waits for
  CLIP to load.

## The job

`look_for` jobs come from `queue_answers`, which asks the run's rows with no answer or a
failed one, within a `limit` on the rank: the trial's size for the trial, none for "Run the
rest". Its config is `{look_for_run_id, phase, limit}`, **never `run_id`**, which
`job_retry` reads as an automated ComfyUI run and refuses.

- **Eligibility is the caption check's** (`caption_check.check_eligible` and
  `eligibility_error`): Send images on for the provider, and the model through the logprobs
  probe. It is checked at start, at each queue, when the job begins and before each image;
  a provider that changes mid-run halts it, and the images it reached keep their answers.
- **Asking is `services/yes_no_image.py`'s `ImageAsker`**, shared with the caption check:
  thinking as the probe found it, the thinking-off fields dropped for a server that refuses
  them, a cut-off answer asked once more at four times the cap. The image is sent as the
  caption check sends it (`image_side`, `contained_path` first).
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
- **Billing is the caption check's**: no token budget and no `llm_usage` rows.

## The routes

`backend/routers/look_for.py`, under `/api/v1/look-for`:

| Route | Does |
|---|---|
| `POST /preview` | The scope's image count, how many have a vector, and `clip_available` |
| `POST /runs` | Makes a run and queues its trial; `trial_size` 0 (or one past the scope) asks every image |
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
