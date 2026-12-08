# M12 — Dataset analyst

**Status: transient.** The design plan for issue #129, "Chat with an LLM". Its place in the
order is in [../roadmap.md](../roadmap.md); the rulings behind it are
[decision 21](../decisions/21-dataset-analyst.md). When a phase lands, move its durable
rationale into the analyst docs family (§ Docs) and delete the phase from here. Delete the
folder when every phase is done or dropped.

## What it is

An LLM that acts as an **analyst** for one dataset. Crucible works out the facts itself —
a health report of findings, the dataset's goal, the user's notes — and hands them to the
LLM, which gives feedback, ranks what matters for the user's goal, and suggests actions.
Performing actions comes last, behind confirmation.

The split is deliberate. **Crucible finds the problems; the LLM explains them.** Findings
are deterministic and testable, and they are useful with no LLM at all. The LLM never has to
discover anything on its own, so a small local model with weak tool calling — the main risk
the roadmap named — can still do the job: reading a short list of findings and talking
about it needs no tool calls, and fits a small context window.

## Branch strategy

**Nothing reaches `main` until the whole feature is done**, these docs included (the user's
ruling, decision 21). Everything lives on `feat/analyst`:

- Each phase is its own branch off `feat/analyst` and goes back in as a reviewed PR, with an
  Opus review before each, as #130 did.
- Merge `main` into `feat/analyst` regularly rather than one rebase at the end, and run
  `python scripts/check_migrations.py` after each merge: Alembic heads can fork even when
  no file conflicts.
- Run the branch's migrations only on throwaway databases, never the dev DB (a migration
  the dev DB has applied strands it when `main` is checked out again).
- One final PR takes `feat/analyst` to `main`, and only then is anything released.
- Phase 0, the test harness, landed: the fake LLM server and `openai` in
  `requirements-ci.txt`, both in `docs/dev/backend-tests.md` § The fake LLM server. Every
  analyst call should go through `openai_compat_captioner.make_client`, which the
  `fake_llm` fixture patches.
- Phase 1, the health report with no LLM, landed in three PRs: the backend (#179), the Health
  page, goal fields and card badge (#180), and the gallery `?filter=` deep link (#181). Its
  record is the analyst docs family, `docs/dev/analyst.md`, and the user doc `docs/analyst.md`.
- Phase 2, the chat without tools, landed in six PRs (#183 to #188): the tables, privacy and
  `build_context`; sending; the chat page; note proposals; "Open beside" with the saved pane
  layout; and the model trials. Its record is `docs/dev/analyst/chat.md`, `sending.md`,
  `chat-ui.md`, `proposals.md` and `trials.md`.
- Phase 3, read-only tools, landed in six PRs (#189 to #194): the prompt naming the fix
  pages; the stream's tool calls and the per-model probe; the tools and their privacy
  filter; the loop in the send path; the UI; and the trials and this wrap-up. Its record is
  `docs/dev/analyst/tools.md`, `tool-registry.md` and `tool-loop.md`, and the user doc
  `docs/analyst-chat.md`; its three rulings are decision 21's amendment of 2026-11-19.
- Phase 4, actions behind confirmation, landed in five PRs (#198 to #201 and this wrap-up):
  the backend with `score`; the confirm card; `move_to_rejects` and
  `delete_duplicate_copies`; `caption_uncaptioned`; and the trials. Its record is
  `docs/dev/analyst/actions.md` and `action-kinds.md`, and the user doc `docs/analyst-chat.md`; its rulings, and why
  an action is a block and not a tool, are decision 21's amendment of 2026-12-05, and the
  rule a later contributor must not break is a CLAUDE.md key invariant.

## Phase 5 — Caption–image agreement (measure first)

Whether a caption describes its image. Measured on one of the owner's real datasets before
anything is built in, the way M7 measured style models (decision 6):

- **Tag captions:** run the WD14 tagger Crucible already has and compare its tags with the
  caption's. Missing or contradicted tags are a direct, readable result.
- **Prose captions:** Long-CLIP (248 tokens, built from CLIP ViT-L/14) and FG-CLIP 2 (196
  tokens, on SigLIP 2).
- **Slow, high accuracy:** a VQAScore run — ask a local vision model "does this image show:
  {caption}?" and read the probability of "yes". Cloud APIs rarely return that probability.
- Ruled out: jina-clip-v2, which is CC BY-NC 4.0 (non-commercial), since Crucible has other
  users.

The useful output is outliers within a dataset ("these 15 captions match their images
worst"), not pass or fail. What measures well becomes an optional job and one more finding.

Planned on 2026-12-06: a docs PR, then 5a, the measurement, with no app code. What 5a's
numbers show decides whether a 5b is built at all, and the user rules on it then.

### The user's rulings (2026-12-06)

1. **The tag check is parked.** No dataset in the dev library has tag captions, and tagging
   one with WD14 to test WD14 is circular. It reopens when a tag-captioned dataset not made
   by WD14 exists.
2. **Gemini 2.5 Flash writes the edited captions** (the free tier, the dev DB's provider):
   about 100 of `test2`'s caption texts go to Google, never an image.
3. **VQAScore is probed before it is planned in.** It is measured only if the local server
   returns token probabilities (`logprobs`) for a vision model. It did, once a thinking
   model was given room to finish its thinking.
4. **VQAScore's result is also read as a flag** (after 5a's run): how many of its "no"
   answers are real mistakes, beside how many edits it catches. This ruling was made on a
   summary that said the bar's three parts passed as written; the Opus review found that
   part 1 passes only if fifth-decimal differences count. Superseded by ruling 5.
5. **VQAScore's score is read as written** (2026-12-06, replacing ruling 4): the probability
   of yes with its decimals, since the bar was set on the score before the run and a yes/no
   reading came after the results. VQAScore passes narrowly. 5b shows the "no" answers as
   its finding, stores the log-odds, and starts by measuring again on a second model or
   dataset.

### 5a — done

Measured on 2026-12-06; the record, with the harness, the pinned models, the bar, the
numbers and the user's review, is [`caption-agreement.md`](../analyst/caption-agreement.md).
Three things went differently from the plan as first written:

- **The edit kinds were assigned in rotation**, since Gemini's own pick was mostly colour.
- **VQAScore ran on whole captions only**, at the user's call to keep it short: the true and
  edited captions first, then the other 704 true captions. Sentence by sentence was dropped
  after it made every CLIP-type model worse.
- **The user's review covered VQAScore's 11 flags**, the only method past the bar's first two
  parts.

**The verdict.** No CLIP-type model clears the bar: they catch another image's caption, not
one wrong detail (paired win 0.67 to 0.77). VQAScore with `qwen3.8-27b` thinking puts 37
edits in the lowest 40, and six to eight of its 11 "no" answers on true captions were really
wrong. Its paired win is 0.86 with the fifth-decimal differences between "yes" answers, as
ruling 5 reads it, and 0.725 as yes or no. The four further captions the bar's "lowest 15"
takes in were clean, so part 3 is 8 of 15, exactly at the bar. **VQAScore passes, narrowly.**

### 5b — the caption check

Planned on 2026-12-07 in this docs PR, which also carries the second measurement (§ The
second measurement), then five PRs (5b-1 to 5b-5), each a branch off `feat/analyst` and
Opus-reviewed before it merges back. An Opus review checked the design below against the
code before it was written down; its nine findings are folded in.

#### The user's rulings (2026-12-07)

6. **Images go only to providers whose `send_images` switch is on.** It is a per-provider
   switch, on by default for a local server and off for a remote one
   (`schemas/openai_provider.py::_is_remote`). The caption check lists only providers with it
   on. The chat still never sends an image, and captioning is not covered by the switch: it
   sends images to whatever provider the user picks, as before, and the docs say so.
7. **The box runs llama.cpp** for the second measurement, since its Strata server returns
   empty `logprobs`.
8. **The second dataset is Warcraft**, read from the production database in read-only mode,
   with 100 Gemini edits written from caption text only, as ruling 2.
9. **5b includes the chat action `check_captions`, and the FG-CLIP 2 check only if it clears
   its own bar.** It did not: it passed on `test2` and failed on Warcraft
   (§ The second measurement), so it is not built.
10. **A token cap is raised, not reported as "unsure"** (proposed in the plan the user
    approved). An answer cut off is asked once more
    with four times the cap; one still cut off stays unchecked and counts as failed, so a
    re-run asks it again.
11. **5b goes ahead, recommending Gemma 4 31B with thinking off and the plain question**
    (after the second measurement). It passes all three parts of the bar on `test2`.
    Warcraft's captions were reviewed by hand, all but its 65 undead characters, so part 3
    has nothing to find there; Warcraft is read as the false-alarm test instead, where 7 of
    596 reviewed captions got a "no". Gemma 4 12B and the negation wording add false alarms
    and are not recommended. The finding lists the "no" answers, as ruling 5 says.

#### The user's rulings (2026-12-08), for 5b-3

12. **The logprobs check runs from the panel as well as Settings.** The panel takes any model
    of a provider that sends images and checks it there; Settings checks the default model.
    "Lists only passed models" would have left a vision model that is not the default
    uncheckable.
13. **The verdict shows on the image detail page**, one line under the caption; no gallery
    badge.
14. **The estimate is a count before the start and a time left while running**, from the
    job's own rate: no timing guess for a model nobody timed.

#### The user's rulings (2026-12-08), for 5b-4

15. **The `check_captions` card starts on the configuration most of the dataset's current
    verdicts came from**, so the new verdicts compare with them; when that one is not
    offered, on the measured one; else on nothing. A note gives the split, as ruling 5 does
    for an aesthetic model.
16. **The finished card gives the "no" count** ("3 of 40 captions may not match"), from the
    check job's own tallies.

#### Storage and staleness

- **Columns on `Image`, deliberately not named `*_score`**, so they stay out of
  `utils.score_columns` and the quality job's `scores_stale` clear predicate
  (`routers/quality.py` `_JOB_SCORE_COLUMNS`, which a column the quality job cannot refresh
  would make un-clearable): `caption_match_logodds` (float), `caption_match_verdict` (`yes`
  or `no`, from the log-odds' sign), `caption_match_model` (the provider's model, thinking
  off or on, and the image side, so a recommendation names a configuration that was
  measured), `caption_match_hash` and `caption_match_at`.
- **`caption_hash`**, a derived column kept by the `caption_text` set-listener in
  `models/image.py` beside `caption_token_count`, computed first. The migration backfills it
  in Python with the hash function from `backend/utils.py`, without the token count's
  skip-on-failure, since a hash cannot fail. Every caption writer assigns through the ORM
  today; an AST guard keeps `caption_text` out of a Core `update(Image)`, which the listener
  does not see.
- **Stale is a comparison, not a flag**: a verdict with `caption_match_hash IS NOT
  caption_hash` (null-safe). The job stores the hash of the caption **as sent**, so a caption
  edited while the question was in flight reads as stale.
- **A pixel rewrite sets `caption_match_hash` to NULL** in `utils.record_in_place`, the single
  site the AST guard already enforces. The job's write is conditional on the row's
  `updated_at` read when the question was sent, so an in-flight answer cannot overwrite that;
  a row changed meanwhile is left unchecked and counted as "changed during the check".
- **Snapshots**: one nullable JSON mirror, `VersionImageState.caption_match`, where NULL means
  "not recorded" (a snapshot from before the migration, which a restore leaves alone) and
  `{}` means unchecked, as `detections` does. Verdict, model and log-odds are diffed; the
  hash and the time are mirrored, not diffed, with a comment saying why. The five columns go
  in `NOT_MIRRORED` naming that mirror; `caption_hash` goes there beside
  `caption_token_count`, since restore re-derives it. All five join `_PIXEL_QUALIFIERS`, so a
  restore whose file write failed puts the verdict back with the pixels it describes
  (PM-032's class).
- **Rebuild paths**: `create_snapshot`, `restore_snapshot`, `duplicate_dataset`'s two branches
  and `batch_copy_dataset` carry the columns, since pixels and caption travel together;
  derivatives (crop, upscale, LUT, detection crop, inpaint) do not.

#### Filter, providers and the job

- **One `caption_match` filter param**, a plain `str` checked in the shared filter validator
  (a 400, like `label_match`): `no`, `unchecked`, `stale` and `needs_check` (unchecked or
  stale), each requiring a caption. One SQL expression serves `_apply_image_filters` and
  `_health_counts_stmt`. It is a `FilterSpec` field and a new `Kind` in
  `frontend/src/utils/filterLink.ts`.
- **Sorting by `caption_match_logodds`** is a gallery sort-menu entry, in
  `_NULLS_LAST_SORT_FIELDS` and in `test_image_sort_plan.py`'s split (PM-036). A finding link
  carries no sort, so the finding opens unsorted.
- **`send_images`**, a nullable column on `OpenAIProvider` (NULL follows `not _is_remote`),
  reset to NULL when the provider's server changes, as `tools_probe` is. It stays apart from
  `analyst_privacy`, whose `images` category remains reserved: moving it would change four
  chat code paths and its default keys on `billed`, not on remoteness.
- **`logprobs_probe`**, a JSON column per model copying `tools_probe` and
  `services/tool_probe.py`: a real image, thinking off first, room to think when the model
  ignores that, and the mode recorded in the entry.
- **The job, `caption_check`**, in a new `caption_check.py` in `backend/services/`: the question and the
  logprobs read ported from the harness's `vqa_ask`, the client from
  `openai_compat_captioner.make_client`, images at the measured side (768 px, or the
  provider's `max_image_px` when smaller), `llm_limiter.slot` and `InOrderCalls` as caption
  jobs use them, and cancel through `job_queue`. The default scope is `needs_check`;
  "re-check all" is an option. Its start function re-checks the switch and the probe, so a
  retry cannot reach a provider switched off since. It is in `job_retry._HANDLERS`, whose
  handler resumes: a re-check keeps "re-check all" and skips what was answered since the
  stopped job began (the user's ruling of 2026-12-07, replacing "turns it off", which
  skipped everything the re-check had not reached). It is not in
  `IMAGE_MODIFYING_JOB_TYPES`; a branch of its own in `TopBar.tsx` invalidates the images and
  health queries.

#### Findings, the start screen and the action

- **`caption_mismatch`** ("captions that may not match their images", the `no` filter) and
  **`captions_unchecked`** (`needs_check`). Both are absent until the dataset has one check,
  as `style_outliers` is. Their fix page is `captioning`, already in `FIX_PAGES`.
- **A "Check captions" panel on `CaptioningPage`**: the provider and model picker lists only
  providers with `send_images` on and a passed probe; the host and paid-call warnings come
  from `analyst_actions._option_warning`; it shows a time estimate. Settings → LLM Providers
  gains the switch and a "Check logprobs" button beside `ToolCheck.tsx`.
- **`check_captions`** takes `captions_unchecked`, modelled on `caption_uncaptioned`: the
  card's choice is the server's filtered provider and model list, its confirmed detail pins
  the switch and probe state as `_caption_detail` pins `providers_key`, and the snapshot
  comes first.
- **The start screen recommends the measured configuration** (ruling 11): a model whose
  `caption_match_model` configuration matches one that passed is marked as measured; any
  other model that passes the probe can still run, unmarked.

#### The PRs

1. **5b-1, storage and providers**: the columns, the migration and its backfill, the
   listener, `record_in_place`, the mirror, the diff, `_PIXEL_QUALIFIERS`, the rebuild
   paths, the filter and sort, `send_images`, `logprobs_probe` and its route, `fake_llm.py`
   taught `logprobs`, and the AST guard. Tests: stale after a caption edit, a pixel edit and a
   restore; a failed-file restore keeping verdict and pixels together; an old snapshot
   leaving verdicts alone; every rebuild path carrying the columns.
2. **5b-2, the job and the findings**. Tests: verdicts and log-odds from the fake server's
   logprobs, the cut-off retry and then a failure, a caption edited mid-check, a provider
   switched off refused at start and on retry, `test_every_filter_spec_selects_exactly_its_count`
   extended.
3. **5b-3, the UI**: the panel, the Settings switch and probe button, the sort entry, the user
   docs (`docs/analyst.md`, `docs/settings.md`, README), and an e2e journey on the fake LLM.
4. **5b-4, the chat action**, its tests and `action-kinds.md`.
5. **5b-5, trials and wrap-up**: a live check in the real app on a throwaway instance, the
   decision 21 amendment, this section moved out of the plan, the roadmap. No CLAUDE.md
   invariant unless review finds one, since CLAUDE.md has about 40 words left.

#### The second measurement

Run on 2026-12-07 on `test2` and Warcraft, on the rig and the box in parallel; the record,
with every number, the user's review and why Warcraft is the false-alarm test, is
[`caption-agreement.md` § The second measurement](../analyst/caption-agreement.md#the-second-measurement-2026-12-07).
In short: Gemma 4 31B with thinking off cleared the bar on `test2` and raised 7 false alarms
in Warcraft's 596 reviewed captions, at 0.3 s a question; a fresh review put 5a's Qwen run
one short of the bar; Gemma 4 12B and the negation wording raised too many false alarms;
FG-CLIP 2's swap check failed on Warcraft.

## Docs

Each phase PR carries its own docs, in one family from the start, since CLAUDE.md's Map has
room for only a few rows:

- A hub, `analyst.md` in `docs/dev/`, with one Map row, and detail files in a `docs/dev/analyst/`
  folder registered in `SPLIT_INDEXES`.
- A CLAUDE.md key invariant for the one rule a later contributor must not break: everything
  the LLM sees goes through `build_context` and its privacy filter.
- User docs: `analyst.md` in `docs/`, a README Docs-table row, and the Settings tab in
  `docs/settings.md`, growing with each phase.

## Open questions

- Whether the pane system is enough for "visible at all times", or an overlay is needed.
  Panes are the first answer ("Open beside", `docs/dev/analyst/chat-ui.md`); use will show
  whether an overlay is still wanted.
- Which local models are good enough. Partly answered: Gemini 2.5 Flash and Qwen 3.8 27B
  pass the trials (`docs/dev/analyst/trials.md`); smaller local models are untested.
- Whether the system prompt becomes user-editable through the app-stored prompts (M5).
- Chats spanning several datasets ("compare these two"). One dataset per chat until asked
  for.
