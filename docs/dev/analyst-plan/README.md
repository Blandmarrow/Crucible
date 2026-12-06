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

## Phase 4 — Actions behind confirmation

- Actions are a typed enum whose parameters are finding ids or `FilterSpec`s. The model never
  supplies a path, a raw filter string or SQL.
- A proposed action is a pending row shown as a confirm card with a preview; confirming calls
  the same services the UI's own routes use, never a parallel path.
- **Every confirmed action takes a snapshot first** through
  `version_service.create_snapshot`, so a bad action is one restore away. When versioning is
  off the action is refused with that reason, and `dataset_busy.ensure_not_busy` applies as
  it does to the UI's routes.
- An idempotency key per action, so a double click does not run it twice.

Planned on 2026-12-05 in six steps: a docs PR, then five PRs (4a to 4e), each a branch off
`feat/analyst` and Opus-reviewed before it merges back. A review agent checked the design
below against the code before it was written down.

### The user's rulings (2026-12-05)

1. **Four actions**: `score` (`unscored_aesthetic`, `unscored_technical`, `stale_scores`),
   `move_to_rejects` (`blurry`, `noisy`, `uniform`, `watermarked`, `nsfw`, `ai_artifacts`),
   `delete_duplicate_copies` (`duplicates`) and `caption_uncaptioned` (`uncaptioned`).
2. **A card may ask the user for a choice from a list the server gives**, never from the
   model; confirm checks the choice against the list. Two cards need one: the captioning
   model, and the aesthetic model (`laion` or `v2_5`), which has no server-side default
   setting (`docs/dev/quality/aesthetic-model.md`).
3. **An action's scope is a finding id only**: the finding's own `filter_spec`, which is
   tested to select exactly its count. A `FilterSpec` parameter waits until an action needs
   a scope no finding gives. This narrows the first bullet above; 4e records it in
   decision 21.

Two more, on 2026-12-05 before 4a began. Both are about `stale_scores`; 4e records them in
decision 21 with the three above.

4. **Re-scoring stale images runs every check their scores came from.** A stale image loses
   its mark only when every score it holds is measured again in one job
   (`docs/dev/quality/scores-stale.md` § The clear predicate), and the score job's defaults
   run only aesthetic and technical. So the action reads which scores the scope holds and
   turns on each check that wrote one (watermark and NSFW included); with none held, the
   technical check alone, since any measurement clears an image with no scores. The card
   lists the checks, since each one loads a model.
5. **The aesthetic model starts on the one most of the scope already used.** One job runs
   one model, and a stale scope can mix `laion` and `v2_5`. The card shows the split and
   pre-selects the larger side; the user can change it. An unscored scope has nothing to
   match, so its card pre-selects nothing.

Four more, on 2026-12-06 before 4c began, about the two file actions. 4e records them in
decision 21 with the five above.

6. **The survivor of a duplicate group is a card choice**, *Keep best* or *Keep first*,
   with *Keep best* pre-selected. These are the Quality page's two bulk buttons
   (`docs/dev/quality/duplicate-resolution.md`), with their rules: *Keep best* skips a
   group with nothing scored and never falls back to first, and the card says how many
   groups it skips. *Keep first* keeps the scan's root, which is only the image the scan
   saw first.
7. **A reject keeps its folder under `rejects/`**: an image in `portraits/` goes to
   `rejects/portraits/`, the shape the run gate files under (`run_gate.py`), so it can be
   put back by hand.
8. **A moved image is flagged `gate_rejected`**, with the finding as its `gate_reasons`, so
   an export and a folder's kept count leave it out as they do the gate's rejects. The flag
   clears itself when the image leaves `rejects/` (`gate_flags.py`).
9. **The health report stops counting images under `rejects/` in its flag findings**
   (blurry, noisy, uniform, watermarked, nsfw, ai_artifacts), so a finding drops once its
   images are filed away and the analyst stops offering the same move. "Under" is the
   gate's rule: any segment of the subfolder is `rejects`.

Four more, on 2026-12-06 before 4d began, about `caption_uncaptioned`. 4e records them in
decision 21 with the nine above.

10. **The action captions with the Captioning page's saved setup** (`captioning_workflow`,
    the app-stored form of M5): its style, prompt, WD14 threshold, target size, strip
    options and delimiter. The card lists what it took. Five parts of it never apply:
    - the scope, since the finding is the scope;
    - `overwrite`, always off;
    - `rename_on_caption`, always off, since a caption action renames no file;
    - `delimiter_mode`, always `overwrite`, since the images have no caption to add to;
    - the extra pipeline steps: step 1 runs alone, and the card says so.

    With nothing saved, the job's own defaults apply. The saved style is used when the
    chosen model offers it; otherwise that model's default, and the card shows which.
11. **The model list is the server's**: the local captioners, the WD14 taggers, the Ollama
    models Ollama reports at that moment, and each OpenAI-compatible provider at its
    `default_model`. A provider with no default model is left off, since the card has no
    free-text model name. With Ollama down, its models are not on the list, and confirm
    refuses one with the same 422 as any choice outside the list.
    The build added one thing: a provider the setup saved with a model of its own is offered
    at that model too, since that value is the user's and not the model's, and ruling 12
    could otherwise never start on it.
12. **The card starts on the saved model** when it is on the list, and on nothing otherwise.
13. **A remote or billed provider gets a warning on the card, and nothing more**: no
    per-provider opt-in and no call cap. The warning says the images leave the machine when
    the provider `is_remote`, and that the calls are paid when it `is_billed`
    (`provider_is_billed`, `docs/dev/llm-providers.md`).

### The protocol: a `crucible-actions` block, not a tool

A fenced block like `crucible-notes` (`docs/dev/analyst/proposals.md`), one action per line:
`move_to_rejects blurry`. A block works for every model, where a tool works only for one that
passed the probe, and a proposal is a final output the model never reads back. The parser is
forgiving about form (case, list markers, `[[finding:id]]` around the id) and strict about
meaning: an unknown action or finding, or a finding the action does not take, is dropped. At
most 5 per reply.

**The finding must be in the reply's own `ChatMessage.findings_summary`**, what that context
showed. The column is NULL when the `numbers` privacy category is off, and then the model saw
no findings: the system prompt leaves out the action section and no action is stored.

### Storage and the registry

- **A `chat_actions` table**, not columns on `chat_proposals`, whose fields are note-shaped:
  `message_id` (cascades with the reply), `seq`, `action`, `finding_id`,
  `count_at_proposal`, `choice` (JSON), `status`, `job_id`, `version_id`, `result` (JSON),
  `error`. The statuses: `pending`, `rejected`, `running`, `done`, `partial`, `failed`,
  `stale`.
- **`analyst_actions.py`** in `backend/services/`, a closed registry like `analyst_tools.TOOLS`.
  Each action has the findings it takes, a title, `choices`, `scope` and `scope_count`,
  `preview` and `execute`.
- **Counts come from `scope_count`, never `finding.count`.** `duplicates` counts groups and
  the action deletes copies.
- Ids are resolved through `routers/images.py::_ordered_ids_query`, imported late as the
  captions tool does: nothing moves out of `images.py` (decision 21's amendment). A scope
  over `SELECT_ALL_ID_CAP` is refused, never cut short.

Each action calls the route or service the UI uses, and each needs something of its own:

| Action | Calls | Also |
|---|---|---|
| `score` | `quality.py::start_score_job` with the ids | every `run_*` flag set for the finding, since the defaults run both; the card says a technical score re-scans duplicates |
| `move_to_rejects` | `image_move.move_to_subfolder` into `rejects/<its folder>` (ruling 7), `rename_on_move=False`, one call per source folder | images already under `rejects/` left out of the scope; `gate_rejected` set (ruling 8); `refresh_stats` after, which the service does not call |
| `delete_duplicate_copies` | `quality.py::resolve_duplicates`, the route both of the Quality page's bulk buttons call, with each group's keep and delete ids (ruling 6) | refused unless every copy's `duplicate_of` root is still in the dataset ("re-scan first"); the card warns about images in a group that are `scores_stale` (a warning, not a refusal: nothing records when a fingerprint was taken, and a re-scan can leave the bit set) and about groups whose frames share a source video, which the Quality page confirms separately |
| `caption_uncaptioned` | `captioning.py::start_caption_job` with the saved setup and its overrides (ruling 10), the model from the card (ruling 11) | never an empty id list, which means the whole dataset; the warning for a remote or billed provider (ruling 13) |

### Confirming, and the job

**`POST /chats/{id}/actions/{aid}/confirm` with `{expected_count, choice}`** runs in this
order:

1. It checks the choice.
2. It refuses when versioning is off or `ensure_not_busy` raises; the row stays `pending`.
3. It recounts, and answers 409 "changed since" when the count is not the one the card
   showed. A finding gone since turns the row `stale`.
4. It **claims** the row, `pending` to `running`, with the conditional update
   `note_proposals._claim` uses. The row is the idempotency key: a double click or a second
   pane gets the 409.
5. It creates an `analyst_action` job and enqueues it.

**The job** first, inside `busy(dataset, "analyst action")`, takes the snapshot
(`create_snapshot(..., source="analyst_action", require_complete=True)`) and resolves the ids,
so the scope is what the snapshot saw. A failure there, a locked file included (PM-021),
fails the action with nothing done. It then releases `busy`, which is not reentrant, and the
services the actions call check it themselves. Then it runs the action:

- A 409 from the action, a restore that started in the gap, fails it with the snapshot kept.
- **The status follows the counts, not only exceptions** (PM-023): `done`, `partial` when
  some files failed or were in use, or `failed`.
- `score` and `caption_uncaptioned` enqueue their own job and record its id. The queue has
  one worker, so the action never waits on it.

A snapshot in manual mode re-reads every file, since the object store saves the bytes once
but not the reads; the card says a large dataset waits on that.

**There is no undo in the chat.** The card links the snapshot on the Versions page, and a
restore is the undo. A rejected action can go back to `pending`. `analyst_action` is not
retryable, since a retry would skip the card.

### The PRs

1. **4a, the backend with `score` only.**
   - The table and its migration.
   - The parser, and `store` called from `chat_runner._finish` beside
     `note_proposals.store`, each in its own `try`.
   - The registry with `score`.
   - The routes: `preview`, `confirm`, `reject`, and `undo` from rejected only.
   - `ActionOut` on the message.
   - The job.
   - The prompt's action section.
   - `strip_blocks` for both fences.
   - `fake_llm.py` presets `actions` and `actions-malformed`.
   - Tests in `test_chat_actions.py`, covering:
     - the parser;
     - only findings the reply saw, and none with `numbers` off;
     - every refusal;
     - a double confirm running once;
     - the snapshot coming before the score job;
     - a failed snapshot running nothing;
     - the run flags per finding;
     - not retryable;
     - a cut-off reply proposing nothing.
   - Record: a new `actions.md` in `docs/dev/analyst/`.
2. **4b, the card.**
   - `ActionCard.tsx` beside `ProposalList.tsx`, showing the count, "Show images" through
     `FilteredImagesModal`, the choice, the refusals, Confirm and Reject, the job's progress,
     and the outcome with the snapshot link.
   - Both fences hidden while a reply streams.
   - `analyst_action` added to `IMAGE_MODIFYING_JOB_TYPES`.
   - An "Analyst action" badge in `VersionsPage`'s `SOURCE_BADGE`.
   - The user docs, in `docs/analyst-chat.md`.
   - `chat-actions.spec.ts` in `frontend/e2e/`: confirmed with versioning on, and refused with it off.
3. **4c, the two file actions.**
   - `move_to_rejects` and `delete_duplicate_copies`, with rulings 6 to 9.
   - The health report's flag findings leaving out `rejects/` (ruling 9).
   - Tests:
     - a restore brings the deleted files back;
     - the missing-root refusal, and the stale-fingerprint and same-video warnings;
     - *Keep best* and *Keep first* each keeping the right image, and unscored groups
       skipped by *Keep best*;
     - `rejects/` left out of the count, the source folder kept under it, and
       `gate_rejected` set;
     - a flag finding no longer counting images under `rejects/`;
     - files in use reported as `partial` (the delete only: a move rewrites a column and
       cannot half-finish);
     - a scope over the cap refused.
4. **4d, `caption_uncaptioned`**, with rulings 10 to 13.
   - The model list on the server, from `captioning.list_models` and the provider rows, in
     the shape of the frontend's `captionModelOptions` (`constants/captionModels.ts`).
   - A server-side reader for the saved setup. Today only the frontend turns it into a
     request (`CaptioningPage.tsx::buildStep1`). The style lists are frontend-only too
     (`constants/captionStyles.ts`); the style fallback needs them on the server.
   - The remote and billed warning on the card.
   - No `dataset_busy` check inside the caption job, as with `score`: neither
     `start_caption_job` nor `start_score_job` checks it, and 4a accepted that for `score`.
   - Tests:
     - never an empty id list, and existing captions left alone;
     - the five overrides, and the defaults when nothing is saved;
     - the style fallback;
     - a provider with no default model left off, and a model off the list refused;
     - the card starting on the saved model.
5. **4e, the trials and wrap-up.**
   - An actions conversation in `scripts/analyst_trials.py`, run live.
   - The rulings as a decision 21 amendment.
   - A CLAUDE.md key invariant in the ~105 words left: an action runs only from a confirmed
     `chat_actions` row, with a snapshot first.
   - This section moved out of the plan.

4c and 4d also run once in the real app on a throwaway instance: confirm an action, see the
snapshot and then the change, and restore the snapshot.

## Phase 5 — Caption–image agreement (measure first)

Whether a caption describes its image. Measured on one of the owner's real datasets before
anything is built in, the way M7 measured style models (decision 6):

- **Tag captions:** run the WD14 tagger Crucible already has and compare its tags with the
  caption's. Missing or contradicted tags are a direct, readable result.
- **Prose captions:** Long-CLIP (248 tokens, built from CLIP ViT-L/14) and FG-CLIP 2 (196
  tokens, on SigLIP 2). Neither licence was confirmed on 2026-11-17.
- **Slow, high accuracy:** a VQAScore run — ask a local vision model "does this image show:
  {caption}?" and read the probability of "yes". Cloud APIs rarely return that probability.
- Ruled out: jina-clip-v2, which is CC BY-NC 4.0 (non-commercial), since Crucible has other
  users.

The useful output is outliers within a dataset ("these 15 captions match their images
worst"), not pass or fail. What measures well becomes an optional job and one more finding.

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
