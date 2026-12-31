# Action kinds

**Status: living.** What the LLM-provider caption/check actions (`caption_uncaptioned`,
`recaption`, `check_captions`), the global threshold action (`set_threshold`), and label
actions (`add_label`, `remove_label`) do, plus pointers to
`look_for` ([look-for.md](look-for.md)) and `update_content_groups`
([content-group-actions.md](content-group-actions.md)): the scopes and findings each takes,
its choices, its refusals and warnings, what `execute` calls, and how its status follows the
counts. The five image- and file-level actions (`score`, `move_to_rejects`, `move_to_folder`,
`delete_duplicate_copies`, `upscale`) live in [action-image-jobs.md](action-image-jobs.md),
and the four caption edits live in [caption-edits.md](caption-edits.md). The machinery every
action shares — the block and its parser, the registry, the `analyst_action` job and the
card — is in [actions.md](actions.md), [action-lifecycle.md](action-lifecycle.md),
[action-job.md](action-job.md), and [action-card.md](action-card.md); the user's rulings are
[decision 21](../decisions/21-dataset-analyst-phases.md)'s amendment of 2026-12-05; the
family hub is [../analyst.md](../analyst.md).

## `caption_uncaptioned`

It takes `uncaptioned` and queues `captioning.py::start_caption_job` with the ids, labelled
"Analyst: …" and tagged `analyst_action_id` (its new `extra_config`, as `score` passes one).
Like `score`, it is `done` once the job is queued; `result.caption_job_id` is what the card
follows, and a job that finds no image still uncaptioned ends it `stale`. **Never an empty id
list**, which `start_caption_job` widens to the whole dataset: `execute` ends `stale` first.

- **The setup is the Captioning page's saved one** (ruling 10), read by
  `caption_setup.read_setup` from `ThresholdSettings.captioning_workflow`, a blob only the page
  used to read (`docs/dev/app-stored-data.md`). `request_fields` builds the request as the
  page's single-step run does, with five parts overridden: the scope is the finding's,
  `overwrite` and `rename_on_caption` are off, `delimiter_mode` is `overwrite`, and the extra
  pipeline steps do not run. A value of the wrong type falls back to its default, and a note
  names it. **With nothing saved, the job's defaults apply**: the Settings page's Captioning
  defaults are first-run fallbacks kept in the browser, which the server cannot read.
- **The model is a choice from `caption_setup.model_options`** (ruling 11): the local
  captioners, the WD14 taggers, what Ollama reports at that moment (nothing when it is down),
  and each OpenAI-compatible provider with `Send images` enabled (`provider_sends_images`) at
  its `default_model`, as `openai_compat:{id}:{model}`. A provider with no default model or
  with `Send images` off is left off. **One addition to the ruling**: a provider the
  setup saved with a model of its own is offered at that model too, labelled "(your saved
  model)", since that is the user's value and not the model's. The card starts on the saved
  model when it is offered (ruling 12, `saved_value`); otherwise the choice's `note` says it
  is not available.
- **Each option carries a `note` and a `warning`**, new optional fields on
  `ChoiceOptionOut` that the card shows for the picked option. The note is the style it will
  use: `style_for` keeps the saved style where the model's style list has it (including
  `ollama` and `openai_compat`, which offer `detailed`, `short`, `tags`, `booru`), else the
  list's default, and WD14 is always `tags`; the note also says when a saved prompt does not
  reach a model that takes none. The warning (ruling 13) says a remote provider sends the
  images off the machine, and a billed one (`is_billed`) pays per image.
- **`detail` pins the setup and the providers** (`Setup.pinned()` and
  `caption_setup.providers_key`, a fingerprint of each provider option's host, remoteness and
  billing). A change before confirm is a 409 that leaves the card pending; after confirm, the
  job fails the action with nothing captioned. Without the providers, a provider moved to a
  remote host or marked billed keeps its option's value and would pass. Ollama's models are
  left out of the fingerprint, since its listing comes and goes; a model of it gone by job
  time fails the action as no longer offered.

`caption_setup` hand-mirrors five frontend pieces: `CAPTIONING_WORKFLOW_DEFAULTS`,
`STYLE_LABELS`, `modelType`, `takesPrompt` and `CaptioningPage`'s `resolveModelId`.
`backend/tests/test_caption_setup.py` checks each, that every saved key is read or named in
its `NOT_READ`, and that `request_fields` sends the same fields as the page's run.

Each preview, confirm and job asks Ollama for its models (`list_vision_models`, a 5 s
timeout). A refused connection answers at once; an unreachable host would hold each for the
timeout, and a pending card re-previews whenever any job ends. Cache the listing if that
shows up in use.

## `recaption`

Decision 25 Step 12 (`backend/services/analyst_recaption.py`, wired in
`backend/services/analyst_actions/` — `caption_actions.py`, `recaption_continuation.py`,
and `registry.py`). Captions or rewrites images with a custom multi-line
prompt (supporting `{previous_caption}` to refine existing captions) on any active finding,
numbered filter or fixed image set, numbered images, or `all`
(`scopes = {"finding", "filter", "images", "all"}`, `findings = frozenset()`, `needs = frozenset()`).

- **Dedicated `crucible-recaption` block (no DB migration).** Because multi-line prompts do
  not fit `crucible-actions`'s 64-character single-line grammar, `analyst_recaption.parse_with_dropped`
  parses fenced `crucible-recaption` blocks in strictly linear time (`MAX_BLOCK_CHARS = 8192`,
  `MAX_PROMPT_CHARS = 4000`): `scope:` first, optional `style:` (allowlisted caption styles;
  `"prose"` maps to `"detailed"`), and `prompt:` last (consuming everything to the closing
  fence verbatim). Each valid block stores `prompt` and optional `style` inside
  `ChatAction.scope_refs` beside the scope reference. Writing `recaption` inside
  `crucible-actions` records a privacy-safe drop reason pointing to `crucible-recaption`.
  `frontend/src/api/chats.ts::stripBlocks` hides the fence from chat bubbles (including
  mid-stream), and `chat_runner._SUGGESTION_BLOCKS_RE` excludes it from prose `invalid_refs`.
- **Prompt-taking models only, cached per preview.** `prompt_model_options` filters
  `caption_setup.model_options` through `caption_setup.takes_prompt` (JoyCaption, Ollama,
  OpenAI-compatible providers; Florence-2, PaliGemma-2, and WD14 are left off because they
  ignore `custom_prompt`), caching `(setup, options)` on `Scope.cache["recaption_env"]` so
  `choices`, `detail`, and `refusals` probe Ollama once per preview. Each option shows its
  post-processing mode (`style` tag vs. prose) and `caption_setup.provider_warning` (remote
  and billed warnings). When the user's saved model does not take a prompt, the choice starts
  unset with a note saying why.
- **Overwrites, prose default, asks about the snapshot, and tries 5 images first.** Runs
  through `captioning.py::start_caption_job` (kept inside
  `backend/services/analyst_actions/caption_actions.py` and
  `backend/services/analyst_actions/recaption_continuation.py` to satisfy
  `test_router_import_guard.py`) with `overwrite=True`, `delimiter_mode="overwrite"`,
  `rename_on_caption=False`, and the saved clean-up/sizing/backup flags from `caption_setup`.
  When a block omits `style:`, `effective_style` defaults to prose (`"detailed"`, or
  JoyCaption's `"descriptive"`) rather than inheriting a saved tag style, so prose prompts
  are never split or deduped as comma-separated tags. Never passes an empty ID list to
  `start_caption_job` (`execute` ends `stale` first; continuation fails with nothing
  queued). Sets `asks = True` so with `analyst_snapshot_before_action` off and versioning
  on, the card asks with two buttons (**Snapshot, then recaption** vs. **Recaption without a
  snapshot**). When more than `RECAPTION_TRIAL_SIZE` (5) images match, `run_mode` defaults
  to `"trial"` (**Try on 5 images first**, taking `ids[:5]`) alongside `"all"`.
- **In-card trial review and **Run the rest**.** A trial stores its 5 `trial_ids` (never
  the full remaining list), `trial_started_at` (UTC ISO timestamp), and `trial_settings`
  (the exact captioning flags/style the trial ran with) on `ChatAction.result`. Once the
  trial job finishes, `GET /chats/{id}/actions/{aid}/continue-preview` checks
  `Image.captioned_at >= trial_started_at` (`load_trial_samples` / `trial_succeeded_ids`):
  only trial images that actually received a caption (or were hand-edited since) are marked
  `captioned=True` and excluded from `remaining_ids`, while failed, cancelled, stopped, or
  snapshot-restored trial images return to `remaining_ids` (`version_service.restore_snapshot`
  clears `captioned_at` on empty restored captions and clamps it to `ver.created_at` when a
  caption changes). The preview also returns the live remaining count, model warning,
  pinned `detail` (`trial_settings`, live `providers_key` via `pinned_model`, `scope_key`,
  `model_value`), snapshot options, and refusals. `POST /chats/{id}/actions/{aid}/continue`
  claims `done → running` atomically (`_claim`), preserves `trial_version_id`/`trial_snapshot`
  in `result`, clears `version_id` and any prior `rest_error`, and enqueues
  `_job_continue_recaption` (optional snapshot + `start_caption_job` on `remaining_ids`
  using `request_fields_from_trial`, so Captioning page edits between trial and rest do not
  alter or break the rest while live provider billing/host drift is still caught). Any early
  failure, stop, queued cancellation, or restart before `start_caption_job` reverts the row
  to `done` with its trial record intact and `result["rest_error"]` set
  ([action-job.md](action-job.md) § Recaption continuation job). The card words its snapshot
  lines per part (e.g. warning when only the rest took a snapshot that restoring it does not
  undo the trial). `_in_flight` compares `Scope.same_target` so overlapping `recaption`
  cards on the same scope block each other even with different prompts.
- **Past-actions privacy.** `_format_past_action` in `backend/services/analyst_context/activity_sections.py` summarizes the
  prompt (up to 80 chars) and trial/rest counts when the parent reply is not withheld, and
  emits `(prompt not shared)` when withheld.

## `check_captions`

It takes `captions_unchecked` (added in 5b-4), and since Decision 25 Step 10 also a numbered
filter or fixed image set (`filter:N`), numbered images (`images:…`), or `all`
(`scopes = {"finding", "filter", "images", "all"}`). It queues
`caption_check.start_caption_check`, the one start path the Captioning page's panel and the
retry handler use, with the ids, labelled "Analyst: …" and tagged `analyst_action_id`. Like
`caption_uncaptioned`, it is `done` once the job is queued; `result.check_job_id` is what
the card follows. An empty id list ends it `stale` before the start, as a job that finds
nothing left to check does. The check itself, its scope (`needs_check`), who may run it and
its outcome, is [caption-check-job.md](caption-check-job.md) § The job. The
`captions_unchecked` finding appears only once the dataset holds a verdict, while `filter:N`,
`images:…`, and `all` let the analyst start caption checking on an unchecked dataset too; on
non-finding scopes `_check_scope_data` narrows the scope through
`caption_match_clause("needs_check")` (leaving out uncaptioned images and current verdicts,
noting their counts on the card) and `_check_preview_filter` adds
`caption_match: "needs_check"` to "Show images" when not already set. `_check_execute` validates the picked model against `confirmed["option_pins"]` via
`_validate_confirmed_pick`, while confirm checks `options_key` and `_attempt` verifies
`scope_key` on non-finding scopes (`pin_finding=False`, so finding cards act on what matches
when the job starts).

- **The model is a choice from `caption_check.check_options`** (`_check_options`), the panel's
  own list: verified models whose logprobs **and** vision probes passed (and not
  `capped_by_probe`) are offered first, and when none is verified yet, unchecked non-failed
  models on Send-images providers are offered instead (auto-probed at Step 0): one option per
  provider and model, its value `{provider id}:{model}`, an opaque key looked up whole. Each
  option's `note` names the configuration its verdicts will carry (`config_label`: model,
  thinking, image side), notes automatic probing when `needs_probe`, whether it is the measured
  one, and how many current verdicts it made; its `warning` is the provider's
  (`caption_setup.provider_warning`, as the panel's).
- **The card starts on the configuration most of the dataset's current verdicts came from**
  (the user's ruling 15 of 2026-12-08), so the new verdicts and their log-odds compare with
  the old ones; when that one is not offered, on the measured one (`is_measured`); else on
  nothing. Current means captioned with a hash that still matches, as the filter reads it.
  Verdicts are matched by model and image side, thinking on and off together: one option
  makes both labels, since a model probed with thinking off can still think on an image
  and the job then records it. **Where two providers offer the match, the card starts on
  the local, unpaid one**, never on a paid one because its name sorts first (the Opus
  review's finding). The choice's `note` gives the split when two models made verdicts,
  or says the most-used one is not offered now.
- **`detail` pins `options_key` and per-option `option_pins`**: `options_key` fingerprints
  every option's provider, host, remoteness, billing, image side, model, thinking mode, and
  probe states, so a change before confirm is a 409. After confirm, `_validate_confirmed_pick`
  (shared with `look_for`) reads `_check_options(db, include_all=True)` (keeping a picked
  unchecked model offered even if another model became verified meanwhile) and checks only the
  picked model's `option_pins` entry: provider settings (`provider_pin`) must match, an
  already-verified pick (`was_verified=True`) must keep its probe state and `thinking` mode,
  while an unchecked pick (`was_verified=False`) may stay unchecked or finish passing before
  execution (failing only if it became failed/capped or provider settings changed).
  `start_caption_check` checks the switch and hard blockers again on its own, so an edit the
  fingerprint misses still cannot send an image.
- **Nothing eligible is a refusal** that names the step actually missing
  (`_no_check_option_refusal`, shared with look-for's card): with no provider sending
  images, where to turn Send images on and the count of providers whose switch is off;
  with one or more sending, that no eligible model is configured on those providers (every
  checked model failed/capped or no default model is set) and where to configure or re-check
  one in Settings → LLM Providers. A local provider sends images by default, so naming the
  switch there sent the user to a box already ticked. The choice is then left out, so confirm
  answers with the refusal rather than a 422 for a missing pick.
- **The finished card gives the "no" count** (ruling 16), read from the check job's row:
  "Check finished. 3 of 40 captions may not match." (`ActionList.tsx`'s `CHECKING` words),
  in warning colour, and the images edited while their question was out, which were left
  unchecked.

## `look_for`

Its rules live with the run it starts: `docs/dev/analyst/look-for.md` § The chat action.

## `update_content_groups`

Its block grammar, patch simulation, inline `committed_claim` execution, save-first
`partial` outcome, and Undo live in [content-group-actions.md](content-group-actions.md).

## `set_threshold`

Decision 25 Step 16 (`backend/services/analyst_actions/threshold_actions.py`, reusing
`reflag_service.preview_reflag(..., threshold_overrides=...)`). Lets the analyst suggest a
change to one of the five score-derived quality flag thresholds (`blur_threshold`,
`noise_threshold`, `uniformity_threshold`, `watermark_threshold`, `nsfw_threshold`) inside
`crucible-actions` (`set_threshold blur_threshold 150`, forgiving about short aliases,
colons/equals, and quotes; `scope_kind="threshold"`, `needs={"numbers"}`, offered even
without tools).

- **Exact before/after preview and shared-threshold warning.** `_threshold_preview_data`
  caches one pinned `preview_reflag` scan on `Scope.cache` for the request. `count` is
  `after_outside_rejects` (matching Health's finding count); `n == 0` is valid (not stale)
  and `SELECT_ALL_ID_CAP` does not apply. Threshold numbers format through
  `threshold_service.format_threshold_value` (exact decimal digits, no scientific notation).
  `detail.notes` always state that quality thresholds are shared by every dataset in
  Crucible, show the live → proposed value and exact before/after counts outside `rejects/`
  (noting rejects parity and `scores_stale` skips whether or not any image is eligible),
  explain when `eligible == 0` but stale or flagged images exist (such as pre-Step-15 or
  detection-sourced watermarks) that stored scores cannot be re-flagged and need re-scoring,
  and clarify that existing flags stay unchanged until re-flagged or re-scored.
  Proposing the live value produces a refusal leaving the card pending; `duplicate_threshold`
  is dropped at parse time with a privacy-safe hint to change it in Settings and re-run
  Technical scoring.
- **Inline Confirm, one-click Undo, and `ReflagModal` follow-up.** Runs with `inline=True`,
  `snapshot="never"`, `changes_images=False`, and `invalidates="thresholds"`. Confirm pins
  `current_threshold` and counts in `detail` (409 on drift), updates `ThresholdSettings` row
  1 (creating it from `DEFAULTS` if missing), and records one `ChatActionChange(kind="threshold")`
  row without touching `Image.quality_flags`. `_threshold_undo` restores the prior value only
  while the live setting still matches what Confirm wrote (409 if changed since, whether via
  Settings or another card). Finished `done` cards also render **Re-flag this dataset…**
  when `eligible_count > 0`, opening Step 15's `ReflagModal` pre-scoped to `[rule.check]`.

## `add_label` and `remove_label`

Batch D2, under rulings 2 and 3 of 2026-12-10 and decision 21's batch D amendment. Both
take any finding, a filter the chat numbered, images it numbered or `all` (since batch E3's
trials) ([actions.md](actions.md)
§ Scopes), with the label's name in quotes: `add_label "needs review" filter:3`. They are
offered only while the chat's Tags category is on, since a label name is a tag.

- **Through the gallery's own code.** `label_service.assign` is the work of
  `POST /labels/assign` (de-dup, unknown ids, `guard_batch_datasets`, the chunked writes),
  moved out of the route so both call it; with `record=True` it also reports which
  (image, label) pairs it added and removed. `label_service.create_label_row` makes a label
  as the route's create does, flushed and not committed.
- **`add_label` creates a name no label has.** The card says so ("Creates the new label…
  Labels are shared by all datasets"), and its `detail` pins the label's id, or `new`. An
  existing label is matched case-insensitively and stored in its own spelling. A note
  counts the images that already carry it, which are left as they are.
- **`remove_label` needs a label that exists**, or the line is dropped at `store`; its
  count is only the scope's images that carry it, so a scope with none is out of date.
- **Run at Confirm** (`inline`): no job and no snapshot, the claim, the assignment, the
  `chat_action_changes` rows and the outcome in one commit. A busy dataset is a 409 that
  leaves the card pending.
- **Undo, exactly as ruling 3 says** (`_label_undo`): take the label off only the images
  the action put it on, put it back only on the images it took it from (and still in the
  chat's dataset), and delete a label it created only if nothing uses it by then. An image
  the user took the label off since is not touched; a label deleted since leaves nothing to
  do, and an add that found the label on every image says there was nothing to take back
  (the label is found from the result when no change was recorded). The result's
  `undo_summary` says what it did.
- **The card refreshes what it changed.** With no job, TopBar's job-end refresh never fires,
  so Confirm and Undo call `invalidateLabelScope` (the label vocabulary, the gallery's
  dots, the chip counts, the export preview) and every pending card's preview.

## Tests

The shared machinery's tests are in [actions.md](actions.md) § Tests and
[action-lifecycle.md](action-lifecycle.md) § Tests; the image/file actions' tests are in
[action-image-jobs.md](action-image-jobs.md) § Tests.

`backend/tests/test_chat_caption_action.py` covers 4d: a real caption job against the fake
LLM, with the saved prompt sent, ruling 10's overrides in the job's config, a captioned image
left alone and a restore emptying the caption and its `.txt`; the remote and billed warnings,
a provider with no default left off, and the saved provider model offered and started on; a
saved model not offered starting the card on nothing; nothing saved; a setup, a provider's
host or billing, or an Ollama model changed after the card captioning nothing; the note for a
style with no prompt; and never an empty id list. `backend/tests/test_caption_setup.py`
covers the reader, the style rule, the overrides, and the mirrors. The e2e journey adds a
second run whose every image fails, which the card must not call finished.

`backend/tests/test_chat_recaption_action.py` covers Decision 25 Step 12 (`recaption`):
linear-time `crucible-recaption` parsing (multi-line prompts, `{previous_caption}`, optional
styles, all four scopes, hostile inputs just under `MAX_BLOCK_CHARS`, privacy-safe drop
reasons, and `crucible-actions` redirect hint); privacy gating (`numbers` off, `captions`
off still offered, and parent-reply withholding in `_past_actions_section`); `takes_prompt`
model filtering, saved non-prompt model note, remote/billed warnings, and `providers_key`
drift; prose default when `style:` is omitted over a saved tag style; unconditional snapshot
asking (`asks=True`, setting ON/OFF × versioning ON/OFF, flipped setting 409); full
trial-of-5 → `continue-preview` → concurrent-safe `continue` → trial-snapshot restore
against `fake_llm` (verifying substituted `{previous_caption}`, exact remaining IDs, and
`captioned_at` reset on restore); failed/stopped/hand-edited trial images returning or
staying out of the rest; `trial_settings` reuse across Captioning page edits; recoverable
continuation revert on cancel, stop, versioning-off, `providers_key` drift, `mark_interrupted`,
and PM-039 reused rowids; finding-scope end-to-end runs; direct `run_mode="all"` and
small-scope runs; and empty-ID, trial-in-progress, zero-remaining, and `_in_flight` guards.
The e2e journey `frontend/e2e/chat-recaption-action.spec.ts` drives `[[fake:recaption-action]]`
through the 5-image trial, in-card sample review, **Run the rest**, snapshot restore, and
rest-only snapshot wording.

`backend/tests/test_chat_check_action.py` covers 5b-4: a real check against the fake LLM on
the unchecked image only, tagged and labelled, a current verdict left alone and a restore
clearing the new one; the options leaving out a failed model, a provider with images off
and an unprobed default, with the measured note and the remote warning; ruling 15's default,
its fallbacks and the split note; the local provider preferred where two offer one model,
and a thinking-on verdict counted for its model; nothing eligible refused with confirm answering the
refusal; a probe re-run before confirm and billing changed after it checking nothing; and
never an empty id list. The e2e journey `frontend/e2e/chat-check-action.spec.ts` confirms
the card on a "no", reads the count on the card, and restores. Decision 25 Step 10's filter,
image-set, `images:`, and `all` coverage lives in `backend/tests/test_chat_scoped_actions.py`
and `frontend/e2e/chat-scoped-actions.spec.ts`.

`backend/tests/test_chat_label_action.py` covers D2's label actions: add creating the label
and Undo deleting it once unused, once only; Undo taking back only what the action did,
leaving an image labelled before and one the user changed since; remove and its Undo
putting the label back only where it was taken; a busy dataset refusing confirm and Undo;
a filter whose images changed while its count did not, refused; two confirms at once
running once; an add that changed nothing undone in those words; and a refusal after the
claim (the new label already made) leaving the card pending with nothing kept. The e2e journey `frontend/e2e/chat-label-action.spec.ts` confirms the card and
undoes it.

`backend/tests/test_chat_threshold_action.py` covers Decision 25 Step 16 (`set_threshold`):
linear-time parsing (aliases, separators, quotes, dedup, `duplicate_threshold`/unknown/range
drops, 40k-space hostility), exact non-scientific threshold formatting (`format_threshold_value`,
preview refusals, and context/past-actions lines), `numbers`-only privacy gating and
`_past_actions_section`, preview parity with `reflag_service.preview_reflag` (`rejects/`,
`scores_stale=True`, plus zero-eligible stale/pre-Step-15-watermark/unscored notes),
zero-flagged (`n == 0`) confirms, already-at-value refusals, threshold/count drift and
concurrent double-confirm 409s, inline execution with `versioning_mode="off"`, and Undo
(including changed-since 409 refusals from Settings or a second card). The e2e journey
`frontend/e2e/chat-threshold-action.spec.ts` drives `[[fake:threshold-action]]` through
preview, Confirm, **Re-flag this dataset…** (`ReflagModal`), and Undo.
