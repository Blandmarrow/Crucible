# Roadmap

**Status: living.** The *sequencing* layer: the order work happens in and what blocks what.
It owns **order and dependencies only**. The *what* is in the linked files, the *why* in
[decisions.md](decisions.md) and the postmortems.

**Keeping this current:** when a task lands, the same session ticks it here and adds the
next one, the same way it runs the drift check. When a milestone completes, the next one
gets expanded into ordered tasks, and the finished milestone shrinks to a one-line "Landed"
entry linking its record in [roadmap-archive/](roadmap-archive/) (status
`archive (landed DATE)`). Archive eagerly, as soon as only open follow-ups remain; any open
box moves to Waiting or Later here.

**Detail is tiered:** the milestone under Now is checkbox-level; later ones are one-line
destinations until the work before them teaches us their shape.

A feature with its own design plan keeps that plan in a transient folder (`TRANSIENT_DIRS`
in `scripts/check_docs.py`); this file names the plan and its place in the order, and never
restates its stages.

**The sections are fixed, in this order:**

1. **Next session**: dated, **at most five items and about 250 words**, only what the next
   session needs to start. Each session *replaces* the block rather than adding to it. A
   closed item moves word for word to a handoff record in `roadmap-archive/`; an open one
   moves to the section below that fits it.
2. **Now**: the one milestone being worked on.
3. **Waiting**: work blocked on the user's decision or on something outside the repo. Each
   entry says what unblocks it.
4. **Later**: open findings and parked designs with no milestone yet, one line each,
   linking the record that holds the full text; where no other record holds it, that is
   [roadmap-later.md](roadmap-later.md).
5. **Landed**: one line per finished milestone or handoff record.

## Next session (updated 2026-12-16, the final review done)

This block lives on `feat/analyst` only: by decision 21 nothing of M12 reaches `main`, the
docs included, until the whole feature is done, follow-up batches D to H included (ruling 9
of 2026-12-10).

1. **The final PR from `feat/analyst` to `main`**: every follow-up batch, A to H, has landed,
   and so has the final review of 2026-12-16 (the doc audit, PR #269; its eight fixes, PR
   #270, with `qa-smoke` green on them). Merge `main` in first and run
   `check_migrations.py`, run `qa-smoke` again if `main` brought anything, and archive M12
   into one Landed line. Then M7's remaining stages (Waiting).
2. **Gemma 4 31B has no result** in batch F's trials: retry at a 32k context only with the
   GPU free and the user's go, timing one request first.
3. **Merge `main` into `feat/analyst` regularly**, with `check_migrations.py` after each;
   split `docs/dev/gallery/drag-drop.md` or `docs/dev/analyst/sending.md` first when next
   appending to either (`pending-splits.md`). Earlier
   blocks: [roadmap-archive/handoff-2026-12-11.md](roadmap-archive/handoff-2026-12-11.md).

## Now

### M12 — Dataset analyst

Issue #129, expanded on 2026-11-18 under [decision 21](decisions/21-dataset-analyst.md).
Plan: a transient folder, retired in 5b-5; its rulings are decision 21's amendments. Gate: every phase below merged into
`feat/analyst` with its tests and docs, then one PR to `main`. Each phase is a branch off
`feat/analyst`, reviewed by Opus before it merges back.

- [x] Phase 0: the test harness, a fake OpenAI-compatible server for pytest and e2e, and
  `openai` in CI's install (`docs/dev/backend-tests.md` § The fake LLM server). PR #178
  into `feat/analyst`, 2026-11-18.
- [x] Phase 1: the health report, the goal field and dataset notes, with no LLM
  (record: `docs/dev/analyst.md`), in three PRs:
  - [x] 1a, the backend: PR #179 into `feat/analyst`, 2026-11-18.
  - [x] 1b, the Health page, the dialogs' goal fields and the card badge, with the user docs:
    PR #180 into `feat/analyst`, 2026-11-18.
  - [x] 1c, the gallery `?filter=` deep link: PR #181 into `feat/analyst`, 2026-11-18.
- [x] Phase 2: the analyst chat without tools, its privacy filter, budgets and streaming
  (record: `docs/dev/analyst/chat.md` and its siblings), in six PRs:
  - [x] 2a, the chat tables, budget settings, provider privacy and `build_context` with the
    preview route (record: `docs/dev/analyst/chat.md`): PR #183 into `feat/analyst`,
    2026-11-19.
  - [x] 2b, sending: the streaming call, a per-provider limiter shared with caption jobs,
    budgets, cancel, the startup sweep and dataset-delete cancel, finding references
    (record: `docs/dev/analyst/sending.md`): PR #184 into `feat/analyst`, 2026-11-19.
  - [x] 2c, the chat page: `chatStore`, the components, `react-markdown`, the Settings
    Analyst tab and the user docs (record: `docs/dev/analyst/chat-ui.md`): PR #185 into
    `feat/analyst`, 2026-11-19.
  - [x] 2d, note proposals: the `crucible-notes` parser, accept and undo, the notes' chat
    columns (record: `docs/dev/analyst/proposals.md`): PR #186 into `feat/analyst`,
    2026-11-19.
  - [x] 2e, "Open chat beside" with the pane layout persisted (record:
    `docs/dev/analyst/chat-ui.md` § Open beside): PR #187 into `feat/analyst`, 2026-11-19.
  - [x] 2e, part two: scripted trials against local models and Gemini Flash, and the
    minimum-model line in `docs/analyst.md` (record: `docs/dev/analyst/trials.md`): PR #188
    into `feat/analyst`, 2026-11-19.
- [x] Phase 3: read-only tools for models that pass a tool-call probe (record:
  `docs/dev/analyst/tools.md`, `tool-registry.md`, `tool-loop.md`; rulings: decision 21's
  amendment of 2026-11-19), in six PRs, #189 to #194, into `feat/analyst`, 2026-11-19.
- [x] Phase 4: actions behind confirmation, each taking a snapshot first (record:
  `docs/dev/analyst/actions.md` and `action-kinds.md`; rulings: decision 21's amendment of
  2026-12-05), planned on 2026-12-05 in five PRs:
  - [x] 4a, the backend with the `score` action only (record: `docs/dev/analyst/actions.md`;
    rulings 4 and 5 on stale scores): PR #198 into `feat/analyst`, 2026-12-05.
  - [x] 4b, the confirm card, the user docs and the e2e journey (record:
    `docs/dev/analyst/action-card.md` § The card; three rulings of 2026-12-06 there): PR #199 into
    `feat/analyst`, 2026-12-06.
  - [x] 4c, `move_to_rejects` and `delete_duplicate_copies` (record: `docs/dev/analyst/actions.md`;
    rulings 6 to 9 of 2026-12-06 in decision 21's phase 4 amendment): PR #200 into `feat/analyst`, 2026-12-06.
  - [x] 4d, `caption_uncaptioned`, the first card choice of a captioning model (record:
    `docs/dev/analyst/actions.md`; rulings 10 to 13 of 2026-12-06 in decision 21's phase 4 amendment): PR #201 into
    `feat/analyst`, 2026-12-06.
  - [x] 4e, the trials with two action conversations, the decision 21 amendment, the
    CLAUDE.md invariant, the `actions.md` split, and an action named alone read as its one
    finding (record: `docs/dev/analyst/trials.md`): PR #202 into `feat/analyst`, 2026-12-06.
- [x] Phase 5: measure caption–image agreement, then build what measures well (record:
  `docs/dev/analyst/caption-agreement.md` and `caption-check.md`; rulings: decision 21's
  amendment of 2026-12-06 to 2026-12-08), planned on 2026-12-06 in PR #203:
  - [x] 5a, the measurement, with no app code (record: `docs/dev/analyst/caption-agreement.md`;
    ruling 5 in decision 21's phase 5 amendment): PR #204 into `feat/analyst`, 2026-12-06.
  - [x] 5b, the caption check, in five PRs after the second measurement (record:
    `docs/dev/analyst/caption-agreement.md`; rulings 6 to 11), planned in PR #205.
    - [x] 5b-1, storage and providers (record: `docs/dev/analyst/caption-check.md`; a stale
      "no" is not a "no", the user's ruling of 2026-12-07): PR #206 into `feat/analyst`,
      2026-12-07.
    - [x] 5b-2, the job and the findings (record: `docs/dev/analyst/caption-check-job.md` § The
      job; three rulings of 2026-12-07 there): PR #207 into `feat/analyst`, 2026-12-07.
    - [x] 5b-3, the UI (record: `docs/dev/analyst/caption-check-panel.md` § The panel; rulings 12
      to 14 of 2026-12-08 in decision 21's phase 5 amendment): PR #208 into `feat/analyst`, 2026-12-08.
    - [x] 5b-4, the `check_captions` chat action (record: `docs/dev/analyst/action-kinds.md`
      § `check_captions`; rulings 15 and 16 of 2026-12-08 in decision 21's phase 5 amendment): PR #209 into
      `feat/analyst`, 2026-12-08.
    - [x] 5b-5, trials and wrap-up: the live check with Qwen 4 on Strata, the `actions-check`
      trial, decision 21's phase 5 amendment and the plan folder retired (record:
      `docs/dev/analyst/caption-check-panel.md` § The live check, `trials.md`): PR #210 into
      `feat/analyst`, 2026-12-08.
- [x] The chat's context meter, and wording that names a context overflow as one (the user's
  call of 2026-12-08, to land before the final PR; record: `docs/dev/analyst/sending.md`
  § The context window; four rulings in decision 21's amendment of 2026-12-08), live-checked
  on Strata and LM Studio, with the Images box reworded: PR #212 into `feat/analyst`,
  2026-12-08.
- [x] The review pass of 2026-12-09: the sidebar in split view, notes limits as settings,
  Check captions from the gallery and image detail with captioning's scope options, the
  Captioning page's Write and Check modes, the Health page's layout, and the gallery's docked
  selection bar and filter row (the user's rulings: decision 21's amendment of 2026-12-09),
  six PRs into `feat/analyst`.
  - [x] 1, the sidebar fix: the URL follows the first pane (record: `docs/dev/panes-routing.md`
    § Split view pane manager): PR #214 into `feat/analyst`, 2026-12-09.
  - [x] 2, notes limits as settings, with each provider's context share in Settings → Analyst
    (record: `docs/dev/analyst/notes.md` § The caps): PR #215 into `feat/analyst`, 2026-12-09.
  - [x] 3, Check captions' scope options, the preview count, and its start from the gallery's
    selection bar and the image detail page (record: `docs/dev/analyst/caption-check-job.md`
    § The job, `caption-check-panel.md` § The panel): PR #216 into `feat/analyst`, 2026-12-09.
  - [x] 4, the Captioning page's Write and Check modes, sharing one "Which images" block, with
    `POST /captioning/preview` behind the run rail's count (record: `docs/dev/captioning/jobs.md`
    § The page's two modes; rulings 8 and 9 in decision 21's amendment): PR #217 into `feat/analyst`, 2026-12-09.
  - [x] 5, the Health page's layout: severity tiles, the goal in place, grouped findings that
    fold, the notes rail, and "Info" for "Note" (record: `docs/dev/analyst/ui.md` § The layout,
    § The notes rail): PR #218 into `feat/analyst`, 2026-12-09.
  - [x] 6a, the gallery's selection bar docked below the grid, customizable and saved on the
    server, with a compact mode for narrow panes (record: `docs/dev/frontend/core.md`,
    `docs/dev/app-stored-data.md`): PR #219 into `feat/analyst`, 2026-12-09.
  - [x] 6b, the gallery's tidy filter row: "Filters · N" with per-dataset pins (a pinned
    filter shows its real control; none pinned by default), chips, and "Add images ▾"
    (record: `docs/dev/gallery/filters.md` § The filter row): PR #220 into `feat/analyst`,
    2026-12-09.
  - [x] The wrap-up: the rulings into decision 21's amendment of 2026-12-09, their rationale
    into the topic files, the plan folder retired: PR #227 into `feat/analyst`, 2026-12-10.
- [x] The branch review of 2026-12-09, at commit `035de0f`: six fixes before the final PR,
  then its smaller code items and doc corrections. Its findings file was deleted with every
  box ticked, in the wrap-up's PR #227; each fix's record is its topic file.
  - [x] The six fixes, each with its test, and finding 6 by the user's ruling of 2026-12-09
    (record: `docs/dev/analyst/action-job.md` § Stopping the job, § Two actions on one finding;
    `docs/dev/analyst/chat-ui.md` § Open beside): PR #221 into `feat/analyst`, 2026-12-10.
  - [x] The smaller code items, with three of the review's claims found to be no fault (record:
    `docs/dev/analyst/sending.md` § Cancel, delete
    and shutdown, `docs/dev/analyst/action-job.md` § The job): PR #222 into `feat/analyst`,
    2026-12-10.
  - [x] The doc corrections, with the four queued doc splits (record: the topic files each
    correction touched; `docs/dev/roadmap-archive/splits-executed.md`): PR #223 into `feat/analyst`, 2026-12-10.
- [x] The caption check sends no temperature, so the model's own setting applies (the user's
  ruling of 2026-12-10, in decision 21's amendment of that day; record:
  `docs/dev/analyst/caption-check-job.md` § The job), live-checked on Strata: PR #224 into
  `feat/analyst`, 2026-12-10.
- [x] Bug: a chat deleted while its action's job took the snapshot failed the job on a stale
  row; it now ends quietly, and two tests whose blocker never held now hold (record:
  `docs/dev/analyst/action-job.md` § The job): PR #226 into `feat/analyst`, 2026-12-10.
- [x] Bug: the yes/no read takes a channel-format model's restated question for its answer
  (`muse-glimmer-30b` in LM Studio, found 2026-12-10; record:
  `docs/dev/analyst/caption-check-job.md` § The logprobs probe). The model was deleted, so
  it cannot be reproduced: the user's call of 2026-12-11 is a fix from the recorded reply,
  checked by unit tests only (decision 21's batch D amendment, ruling 8): PR #237 into
  `feat/analyst`, 2026-12-11.
- [x] An accepted suggestion offers Undo only when the server would take it: the user's call
  of 2026-12-11, after the live check found the row offering an Undo that could only answer
  409 (record: `docs/dev/analyst/proposals.md` § The page): PR #235 into `feat/analyst`,
  2026-12-11.
- [x] The `source_stats` tool and a Sources privacy toggle: image counts by resolved source
  and license, found missing in a live chat on 2026-12-10. The user's rulings of that day: a
  tool only, no context section; Sources follows the billed default like the other boxes
  (record: `docs/dev/analyst/tool-registry.md`, `docs/dev/analyst/chat.md` § The categories):
  PR #225 into `feat/analyst`, 2026-12-10.
- [x] Follow-ups from the review of 2026-12-10 of what the chat sees and does (rulings:
  decision 21's amendment "images, labels, looking for a detail, and the action snapshot"),
  in eight batches. None is designed yet. A and C depend on nothing; then two chains,
  B → D → E and B → F → G; H last. They land on `feat/analyst` before the final PR, by the
  user's ruling of 2026-12-10: M12 is not merged until they are done.
  - [x] A, context sizing: history and tool results sized to the context window, a billed
    cap in Settings → Analyst (record: `docs/dev/analyst/chat.md` § Sizing to the window;
    rulings in decision 21's batch A amendment): PR #229 into `feat/analyst`, 2026-12-10.
    The recall trial ran on 2026-12-11 on two local models and kept the ceiling at 96,000
    (record: `docs/dev/analyst/trials.md` § History recall).
  - [x] B, the read tools (ruling 6). First, image numbers the server resolves, as it does
    note numbers, which the label action, `get_image` and `view_images` all name images by.
    Then `get_image`; a tool that returns a filter's count as a gallery link chip, so the app
    finds and the model picks the filter; paging on `sample_captions`, whose same filter now
    always returns the same 20; subfolder, label and detection filters; and the small views:
    subfolder, label and detection counts, edit history, captions by model, frames per video,
    and generated images from the metadata already stored, with prompts behind a privacy
    category. Designed with the user on 2026-12-11 (rulings: decision 21's batch B
    amendment), in three PRs:
    - [x] B1, image and filter numbers per chat, `get_image`, `count_images`, the chips and
      the Prompts category (record: `docs/dev/analyst/refs.md`): PR #230 into
      `feat/analyst`, 2026-12-11.
    - [x] B2, subfolder, label and detection-class filters, their privacy gate and the
      gallery link, `sample_captions` paging (record: `docs/dev/analyst/tool-registry.md`,
      `docs/dev/gallery/state.md`): PR #231 into `feat/analyst`, 2026-12-11.
    - [x] B3, `breakdown`, the context line and the trials (record:
      `docs/dev/analyst/tool-registry.md`, `trials.md`): PR #232 into `feat/analyst`,
      2026-12-11. Live-checked in the app (`docs/dev/analyst/refs.md` § The live check),
      and the trials run on Qwen 4 and Gemma 4 12B on 2026-12-11.
  - [x] C, proposals (ruling 7): set the goal, target resolution and default licence, and
    dismiss a finding, on the note proposals' machinery rather than actions (record:
    `docs/dev/analyst/proposals.md` § Settings and dismissals; rulings in decision 21's
    batch C amendment): PR #228 into `feat/analyst`, 2026-12-10. Live-checked on Qwen 4,
    2026-12-11 (`docs/dev/analyst/proposals.md` § The live check).
  - [x] D, the action framework and labels, after B: the snapshot setting (ruling 5); a
    filter or image scope for an action; a per-action Undo; the label action, which creates,
    applies and removes, with no snapshot (rulings 2 and 3); and an upscale action for
    `low_resolution` (ruling 7). Designed with the user on 2026-12-11 (rulings: decision
    21's batch D amendment), in four PRs:
    - [x] D1, the snapshot setting in Settings → Analyst, pinned at Confirm, and the card
      saying whether a snapshot will be taken (record: `docs/dev/analyst/actions.md` § The
      snapshot setting): PR #238 into `feat/analyst`, 2026-12-11.
    - [x] D2, filter and image scopes, `add_label` and `remove_label` run at Confirm, the
      change-record table and their Undo, and thumbnails on every pending card (record:
      `docs/dev/analyst/actions.md` § Scopes, `action-kinds.md` § `add_label` and
      `remove_label`): PR #239 into `feat/analyst`, 2026-12-11.
    - [x] D3, the upscale action, shrinking to the target short side, with the two buttons
      when it replaces images and the setting is off (record: `docs/dev/analyst/action-kinds.md`
      § `upscale`): PR #240 into `feat/analyst`, 2026-12-11.
    - [x] D4, the trials with label and upscale conversations on local models, a live check
      in the app, four prompt lines and the doc audit (record: `docs/dev/analyst/trial-runs.md`
      § Batch D, four runs each): PR #242 into `feat/analyst`, 2026-12-11.
  - [x] E, caption edits, after D (rulings 7 and 8): find and replace, a trigger word, tag
    synonyms, on D's scope, with an Undo that skips a caption edited since. Designed with the
    user on 2026-12-11 (rulings: decision 21's batch E amendment, in
    `docs/dev/decisions/21-dataset-analyst-followup-actions.md`), in four PRs:
    - [x] E0, the doc splits E appends to (`trials.md`, decision 21, `docs/analyst-chat.md`)
      and the batch E amendment (record: `docs/dev/roadmap-archive/splits-executed.md`): PR
      #243 into `feat/analyst`, 2026-12-11.
    - [x] E1, a second quoted argument and the `all` scope, `replace_text`, the shared
      caption-edit core, Undo by caption hash, the card's before and after examples, and
      "Whole words only" on the Bulk Edit page (record: `docs/dev/analyst/caption-edits.md`):
      PR #244 into `feat/analyst`, 2026-12-11.
    - [x] E2, `add_trigger_word`, `remove_trigger_word` and `merge_tags`, with an e2e journey
      (record: `docs/dev/analyst/caption-edits.md`): PR #245 into `feat/analyst`, 2026-12-12.
    - [x] E3, the trials on Qwen 4 and Gemma 4 12B, a live check, prompt lines and the doc
      audit, with `all` for the label actions too (record: `docs/dev/analyst/trial-runs.md`
      § Batch E, four runs each; `docs/dev/analyst/caption-edits.md` § The live check): PR
      #246 into `feat/analyst`, 2026-12-12.
  - [x] F, images in the chat, after B (ruling 1): the Images category unlocked, a
    per-model vision check, `view_images`, attaching from the gallery and the detail page,
    and an image sent once rather than with every turn's history. Designed with the user on
    2026-12-12 (rulings: decision 21's batch F amendment, in
    `docs/dev/decisions/21-dataset-analyst-followups.md`), in five PRs:
    - [x] F0, the batch F amendment and the split of `splits-executed.md`, queued since
      batch E (record: `docs/dev/roadmap-archive/splits-executed.md`): PR #247 into
      `feat/analyst`, 2026-12-12.
    - [x] F1, the vision check and its button, the Images category behind its four gates,
      and the image payload (record: `docs/dev/analyst/images.md`): PR #248 into
      `feat/analyst`, 2026-12-12. Live-checked on Gemini 2.5 Flash; a local model not yet.
    - [x] F2, attachments: numbers per chat, the send-once rule, the chips, "Ask the
      analyst" in the gallery's selection bar and on the image detail page, and thumbnails
      in "What gets sent" (record: `docs/dev/analyst/images.md` § Attachments): PR #249 into
      `feat/analyst`, 2026-12-12. Live-checked on Gemini 2.5 Flash.
    - [x] F3, `view_images`, its images in a user message after the tool results, and
      thumbnails in a tool call's details (record: `docs/dev/analyst/images.md`
      § view_images): PR #250 into `feat/analyst`, 2026-12-12.
    - [x] F4, a drop onto the chat, the trials on Qwen 4, Gemma 4 12B and Gemini 2.5 Flash,
      a live check and the doc audit (record: `docs/dev/gallery/drag-drop.md` § Dropping
      cards onto the analyst chat; `docs/dev/analyst/trial-runs.md` § Batch F, images):
      PR #251 into `feat/analyst`, 2026-12-12.
    - [x] After F4, Gemma 4 12B's darker colours found to be flat one-colour images only, the
      docs corrected, and the trial squares framed in grey; asking the vision check for the
      background's colour was built and dropped, PR #252 closed (record:
      `docs/dev/analyst/trial-runs.md` § Batch F, images): PR #253 into `feat/analyst`,
      2026-12-12.
  - [x] G, "look for X", after D and F (rulings 4 and 7): a CLIP text search ranks the
    candidates, the vision yes/no job decides, and its matches become a label. Its design
    includes a measurement on real images of how well each model finds the detail asked
    for, as phase 5a measured before the caption check was built (the user's call of
    2026-12-12): the vision check is a gate, and an easy one. Measurement designed with
    the user on 2026-12-12 to 2026-12-14 (rulings: decision 21's batch G amendment, in
    `docs/dev/decisions/21-dataset-analyst-followup-actions.md`):
    - [x] G0, the batch G amendment and these boxes: PR #255 into `feat/analyst`,
      2026-12-14.
    - [x] G1, the measurement, with no app code (record:
      `docs/dev/analyst/look-for-measurement.md`), in two PRs, paused between them at the
      user's call of 2026-12-14:
      - [x] G1a, `backend/scripts/look_for.py` and its tests, the detail list, the CLIP
        ranking, Gemma 4 31B on every image of both sets, and Qwen 4's sample on `test2`:
        PR #256 into `feat/analyst`, 2026-12-14.
      - [x] G1b, Qwen 4's sample on Warcraft, three rounds of review (311 judgements),
        Qwen3.8-Flash-Next added, the report and the user's verdict (ruling 12): PR #257
        into `feat/analyst`, 2026-12-15.
    - [x] G2, the app, planned with the user on 2026-12-15 (rulings 13 to 19 of the batch G
      amendment; record: `docs/dev/analyst/look-for.md`), in four PRs:
      - [x] G2a, the backend: the run tables, the CLIP order, the `look_for` job on the
        caption check's per-image call, the routes, the gallery filter and the label route:
        PR #258 into `feat/analyst`, 2026-12-15.
      - [x] G2b, the gallery's "Look for…" dialog, its past runs and the filter chip, with
        the user docs and an e2e journey: PR #259 into `feat/analyst`, 2026-12-15.
      - [x] G2c, the chat action `look_for`, its card and what the model sees of a run: PR
        #261 into `feat/analyst`, 2026-12-15.
      - [x] G2d, the chat trials, a live check on Gemma 4 31B, the "not this" check on G1's
        glasses-glare images, and the doc audit: PR #262 into `feat/analyst`, 2026-12-15.
  - [x] H, content balance from the stored embeddings (ruling 6): the largest, and last. Designed
    with the user on 2026-12-16 (rulings: decision 21's batch H amendment, in
    `docs/dev/decisions/21-dataset-analyst-content-balance.md`): a measurement first, then a
    Content section on the Health page; recorded in PR #263 into `feat/analyst`, 2026-12-16.
    Its PRs, planned with the user on 2026-12-16 (H0 folded into H1a, at the user's call):
    - [x] H1, the measurement, with no app code (record:
      `docs/dev/analyst/content-measurement.md`), in two PRs:
      - [x] H1a, the roadmap boxes, `backend/scripts/content_groups.py` and its tests, the
        groupings of `test2` and Warcraft, the timing and the judging sheet: PR #264 into
        `feat/analyst`, 2026-12-16.
      - [x] H1b, the user's judging (the first sheet could not fail, so an odd-one-out
        test was added before it was judged), the report and the verdict: CLIP failed on
        `test2` (60% against 70%) and passed on Warcraft, and the user chose a smaller H
        (ruling 16): PR #265 into `feat/analyst`, 2026-12-16.
    - [x] H2, the app, smaller by ruling 16: the Health page's Content section and the
      gallery's Typical filter, with no findings and no chat view (record:
      `docs/dev/analyst/content-groups.md`). Planned with the user on 2026-12-16 (rulings
      17 to 20), in three PRs:
      - [x] H2a, the backend: `content_grouping.py` moved out of the harness, the three
        tables, `/content-groups` and the `content_group`/`content_typical` filter keys:
        PR #266 into `feat/analyst`, 2026-12-16.
      - [x] H2b, the Health page's Content section, the gallery chip and its Typical select,
        the user docs (`docs/content-groups.md`) and an e2e journey on seeded vectors: PR
        #267 into `feat/analyst`, 2026-12-16.
      - [x] H2c, a live check on a throwaway instance (`test2` reproduced H1 exactly; 9,247
        vectors in 0.72 s) and batch H's doc audit; M12's whole re-audit is the final PR's:
        PR #268 into `feat/analyst`, 2026-12-16.
- [x] The final review of 2026-12-16, at commit `5364d177`: the whole branch read again
  before it goes to `main`, with every finding held to the user's bar of that day (a real
  user or API call can trigger it, and it has real impact). Two PRs:
  - [x] The doc audit, the re-audit of every doc changed since `035de0f`: 33 files brought
    up to the final code (record: the topic files each correction touched): PR #269 into
    `feat/analyst`, 2026-12-16.
  - [x] The eight code findings, seven with a test seen to fail on the old code: a queued
    action job that ran a card nobody confirmed
    (`docs/dev/postmortems/PM-039-a-reused-rowid-named-another-chats-action.md`), the
    history rule following a quote through a later reply, the budget hold, and five smaller
    ones (record: `docs/dev/analyst/action-job.md` § The job, `chat.md` § History,
    `sending.md` § Budgets; the user's three calls of 2026-12-16 on findings 5, 7 and 8 are
    in the PR): PR #270 into `feat/analyst`, 2026-12-16.
- [ ] The final PR from `feat/analyst` to `main`, with the user docs complete, after the
  final review above: `qa-smoke`, and archive M12 into one Landed line.

## Waiting

### M7 — Style embedding

Waits on M12, which grew out of M11's #129, by the user's ordering of 2026-11-13 (M11 ahead
of M7's Stage 3); nothing else blocks it.
Gate: the layer and blend change merged with its docs, then the remaining stages expanded here
in their plan's order. Plan: [style-embedding-plan/README.md](style-embedding-plan/README.md).
Stage 2 there (DINOv3) is not built, by
[decision 6](decisions/06-layer-7-default-and-no-new-style-model.md). Does not wait for M4 ([decision 5](decisions/05-m7-goes-ahead-without-m4.md)).

- [x] Test DINOv3, Kaloscope 3.0, CSD and PE-Core (2026-11-02 to 2026-11-03, no app code):
  none adopted, and the layer 7 default stands
  ([decision 6](decisions/06-layer-7-default-and-no-new-style-model.md)). Results:
  `docs/dev/quality/style-evaluation.md` § Other models were measured and not adopted.
  Reopening a model needs a superseding entry, then an adoption plan: licence, its own
  embedding column and discriminator, residency.
- [x] Port from `style-embedding-measurement`: merged 2026-11-03 as PR #108.
- The full text of these boxes, with the run results and commit hashes, is in
  [roadmap-archive/handoff-2026-11-13.md § M7's done boxes](roadmap-archive/handoff-2026-11-13.md#m7s-done-boxes).
- [x] Stage 2b: stop the layer labels asserting things nobody measured
  (`DINO_LAYER_LABELS`). Merged 2026-11-08 as PR #119. Detail:
  [style-embedding-plan/README.md § Stage 2b](style-embedding-plan/README.md#stage-2b--stop-the-layer-labels-asserting-things-nobody-measured).
- [x] Plan and build the CLIP QuickGELU fix (2026-11-13, `fix/clip-quickgelu`,
  [decision 17](decisions/17-clip-quickgelu-fix.md)): one builder with QuickGELU, and a
  migration that clears old vectors and watermark results and re-labels old LAION scores.
  Measured shift: `docs/dev/quality/style-evaluation.md` § The CLIP QuickGELU fix.
- [x] Merge `fix/clip-quickgelu`: PR #154, 2026-11-13. The migration and the re-score flow
  were run end to end on a throwaway instance (decision 17 § How it's verified). After the
  merge, the real migration over seeded old-build rows was run on another throwaway
  instance, and the "LAION (old build — re-score)" label was seen in a headless browser on
  the Quality page's coverage line and the Stats page's Aesthetic tile, with no page errors.
- [ ] Stage 3: dense features for prompt-free subject masks. Untested; separate from style
  scoring.

### M4 — Rating feature (held)

Waits on the user's decision to ship it. Gate: the rating column and head phase 0 shipped
with their user docs, and the learned head either shipped or ruled out by phase 0's numbers.
Build order and stage detail:
[rating-plan/README.md § Sequencing](rating-plan/README.md#sequencing), which the port brings up
to date. Open rulings go in the decision log as they are made.

- [x] Token UI (§6) and the aesthetic model picker (§2), both shipped 2026-08-02.
- [x] The rating column (§1) and head phase 0 (the rating event log and metrics page), with rebindable rating keys and old snapshots
  leaving ratings alone. Ported 2026-11-02 on `feat/m4-rating-port` (67ac441, 9004f18,
  4233da1, ce0c788), every gate green. The user chose not to ship it yet, so PR #106 was
  closed; the source branch, `feat/scoring-arc`, is deleted.
- [ ] Merge `feat/m4-rating-port` once the user decides to ship the feature:
  1. **Until it is rebased past M9 stage 2, do not start the branch on a real datasets
     folder**: its startup sweep has no dot-skip and deletes `.orphaned` with everything
     parked there (`docs/dev/dataset-folders.md` § Two known costs).
  2. Rebase onto `main` and re-run the gates. Its migrations end at `e7c4a1b9d2f6`;
     re-parent its first, `c3b8e1d7a52f`, onto whatever `main`'s head is at the time.
  3. Resolve the overlap with M7, six files in all
     ([decision 5](decisions/05-m7-goes-ahead-without-m4.md)), among them
     `SelectionToolbar.tsx`, `queryKeys.ts` and `ImageDetailPage.tsx`; and M9's, listed in
     [scale-plan/README.md § Interaction with the other milestones](scale-plan/README.md#interaction-with-the-other-milestones).
  4. Check every path added to `main` since the branch was cut. A clean port only
     reconciles lines that clash, and a missed mirror or rebuild path fails silently.
     Since the CLIP fix, the unrebased branch builds CLIP the old way: never run it on a
     database migrated past `f3a8d1c6b9e2`, or it writes old-build vectors and `laion`
     scores again ([decision 17](decisions/17-clip-quickgelu-fix.md)).
  5. Port its doc changes by hand into `main`'s layout: decision 4 (rating keys and old
     snapshots, unaffected; `main`'s next new decision is 17), the rebuilt
     `rating-plan/README.md`, and its ticks onto this file's sections.
- [ ] The learned head (§3, phases 1+). Needs the port and re-ratings to measure. Not built if
  phase 0 shows an existing scorer already near its ceiling.
- DINOv3 (§5) stays deferred, the lowest priority. M7's plan supersedes §5, so it is settled
  there.

### Unblocked when M4 merges

M8's open items, each needing M4's rewrite of the files it touches. Detail:
[cleanup-plan/README.md](cleanup-plan/README.md); record:
[roadmap-archive/m8-structural-cleanup.md](roadmap-archive/m8-structural-cleanup.md).

- [ ] Item 9's remainder: chunk batch move and copy to another dataset.
- [ ] Follow-up 15: commit the row before the thumbnail in `images.py`'s single-image copy
  crop and `crop_upscale`'s new-file worker, as follow-up 14 did for the batch paths.
- [ ] Stage 5: `SelectionToolbar` dialogs into forms.
- [ ] Stage 6: the detail page's inline tools onto those forms.
- [ ] Stage 7: `StatsPage` into files.
- [ ] Stage 8: split `images.py` by section.

### M5 cleanup

- [ ] One release after PR #101: delete the legacy keys, the import code and the plan
  folder, [server-state-plan/](server-state-plan/README.md). Waits on a release so browsers
  have copied their data over. **Unblocked**: #101 shipped in `Version-1.2.2`, and
  `Version-1.3.0` followed. Its release notes say "update to 1.3 or later first"
  ([decision 19](decisions/19-release-versioning.md)). Record:
  [roadmap-archive/m5-app-stored-prompts.md](roadmap-archive/m5-app-stored-prompts.md).

### M11's last box

Waits on the issue's reporter. M11 itself is archived:
[roadmap-archive/m11-open-enhancements.md](roadmap-archive/m11-open-enhancements.md).

- [ ] #48 Toggle thumbnails: ask the reporter what the problem is first. The likely fix is a
  thumbnail size setting (today `thumbnail_size = 256` in `backend/config.py`, set only by
  environment variable) plus the existing Rebuild thumbnails job. Full resolution in the
  gallery as an opt-in at most; thumbnails stay on, since other views depend on them.

### Upstream

- [ ] Remove the `minimatch` override in `frontend/package.json` (PR #111, for
  GHSA-g3hv-75wg-m249) once `eslint` and `typescript-eslint` depend on `minimatch ^11`
  themselves. Check with `npm view eslint dependencies.minimatch`. **Unblocked** (checked
  2026-12-05): their latest releases ask for `^11.0.5` and `^11.0.1`, but the installed
  `eslint` 10.7.0 and `typescript-eslint` 8.64.0 still ask for `^10`, so upgrade both
  first. PR #195 raised the override to `^11.0.10` for GHSA-cf2h-pxjq-68xw meanwhile.

## Later

Each line links the record that holds the full text.

- `test_gpu_executor_guard.py` cannot see a direct GPU call made on the event-loop thread,
  and wants a rule for direct calls
  ([m10-job-throughput.md § Left open](roadmap-archive/m10-job-throughput.md#left-open)).
- `/pipeline` refuses `save_backup` and `rename_on_caption`; wiring them up is parked, and
  how is in `CaptionPipelineRequest`'s docstring (`backend/routers/captioning.py`)
  ([m10-job-throughput.md § Left open](roadmap-archive/m10-job-throughput.md#left-open)).
- Not checked by hand: M9 stage 11's index and gallery changes in a browser, stage 4's
  polling against a real job, and the Stats page under the pin in a browser
  ([m9-scale-and-data-safety.md § Left open](roadmap-archive/m9-scale-and-data-safety.md#left-open)).
- Parked, each with a trigger, in [scale-plan/README.md](scale-plan/README.md): the side
  table ([decision 15](decisions/15-big-columns-stay-in-the-row.md)), stage 4's full design,
  the small-subfolder score sort, stage 11's cache header and style scoring's sort per page.
- Parked: M10's T6, a first-run weight download stalling the GPU thread
  ([throughput-plan/README.md § T6](throughput-plan/README.md#t6--fetch-model-weights-off-the-gpu-thread-parked)),
  and the plan's untimed
  [open questions](throughput-plan/README.md#open-questions-for-later).
- One docs seam is queued in [pending-splits.md](pending-splits.md): this file's own M12
  record, archived at the final PR to `main`.
- `model_manager._load_aesthetic_sync`'s first-run check looks for CLIP in
  `openai/clip-vit-large-patch14`, but open_clip loads it from
  `timm/vit_large_patch14_clip_224.openai`. Only the "Downloading…" progress message is
  affected. Found while planning the CLIP fix (2026-11-13).
- The detail page's crop box trusts the browser to apply EXIF orientation in PNG and WebP
  ([details](roadmap-later.md#crop-box-and-exif-orientation-in-png-and-webp)).
- Four routes still widen `image_ids: []` to the whole dataset, left as they are by the
  user's choice of 2026-11-14
  ([details](roadmap-later.md#four-routes-widen-an-empty-id-list)).
- An **Add to compare** tray, for "Compare with…" on the ComfyUI page and a third entry in
  the detail page's Compare menu
  ([details](roadmap-later.md#an-add-to-compare-tray)).
- A technical-only scoring run still needs torch
  ([details](roadmap-later.md#technical-only-scoring-still-needs-torch)).
- No check stops a fixed Tailwind palette class or hard-coded colour from coming back
  ([details](roadmap-later.md#no-guard-against-fixed-palette-colours)).
- `bg-accent/10`, the selected model row's tint, generates no CSS
  ([details](roadmap-later.md#the-accent-tint-generates-no-css)).
- Duplicates across datasets (issue #9), parked by the user on 2026-11-14
  ([details](roadmap-later.md#duplicates-across-datasets)).
- Keyboard navigation (issue #16), parked by the user on 2026-11-14
  ([details](roadmap-later.md#keyboard-navigation)).
- Face similarity (issue #90), researched 2026-11-13 and parked by the user
  ([details](roadmap-later.md#face-similarity)).

## Landed

- **M1 — Drift check upgrade** (2026-10-29): the reference checker, CI on every PR, this
  roadmap and the decision log. Record:
  [roadmap-archive/m1-drift-check-upgrade.md](roadmap-archive/m1-drift-check-upgrade.md).
- **M2 — CLAUDE.md** (2026-10-29): a Verification section with one gate table, and CLAUDE.md
  back under budget at 5,399 words. Record:
  [roadmap-archive/m2-claude-md.md](roadmap-archive/m2-claude-md.md).
- **M3 — The split queue** (2026-10-30): every over-budget doc split, four families behind
  hubs, and README's budget raised to 4,000 rather than cut. Record:
  [roadmap-archive/m3-split-queue.md](roadmap-archive/m3-split-queue.md).
- **M5 — App-stored prompts** (2026-10-30, PR #101): saved prompts moved from the browser to
  the database in five stages. Its cleanup waits a release, under Waiting. Record:
  [roadmap-archive/m5-app-stored-prompts.md](roadmap-archive/m5-app-stored-prompts.md).
- **M6 — ComfyUI per-row folders and automation** (2026-11-07, PR #110): per-row output
  folders, blueprints with the outline call, Top up and the rewrite pass, automated runs with
  the goal loop, gate, budgets, dry run, snapshot and recipes, the ComfyUI page rework, and two
  installs sharing a 16 GB card. Record:
  [roadmap-archive/m6-comfy-automation.md](roadmap-archive/m6-comfy-automation.md).
- **M8 — Structural cleanup** (2026-11-08, PRs #114 to #117 and #120): the four bugs and
  most of their follow-ups, a shared image-scope helper, a shared upscale and LUT job loop, the
  `DatasetsPage` dialogs and the coverage config. What is left waits on M4, under Waiting.
  Record:
  [roadmap-archive/m8-structural-cleanup.md](roadmap-archive/m8-structural-cleanup.md).
- **M9 — Scale and data safety** (2026-11-12, PRs #124 to #143): a unique tie-breaker for
  every gallery sort and the index it cost, an orphan sweep that moves folders aside, scoring
  that commits per chunk and can be retried, Stats lists fetched on demand, paged style
  similarity, the paid-call cap counting caption calls, the hot-path wins, three rounds of
  measurement up to 1M rows, and [decision 15](decisions/15-big-columns-stay-in-the-row.md):
  no side table yet, and the Stats scans pinned to their index with a plan guard. Record:
  [roadmap-archive/m9-scale-and-data-safety.md](roadmap-archive/m9-scale-and-data-safety.md).
- **M10 — Job throughput** (2026-11-12, PRs #145 to #149): the technical scorer on 4
  cores, concurrent remote caption requests
  ([decision 16](decisions/16-concurrent-caption-requests.md)), parallel import with one
  decode per file, the decode share timed on two cards, and the GPU checks preparing
  images ahead, 2.3× to 3.6× faster with identical scores. T6 parked. Record:
  [roadmap-archive/m10-job-throughput.md](roadmap-archive/m10-job-throughput.md).
- **Handoff notes, 2 to 9 November 2026**: the closed items of this file's Next session
  block (M6's loose ends, the M7 port, M8's follow-ups, PRs #131 and #132, Copy from plan),
  moved out on 2026-11-09. Record:
  [roadmap-archive/handoff-2026-11.md](roadmap-archive/handoff-2026-11.md).
- **Handoff notes, 10 to 13 November 2026**: the Next session block of 2026-11-12 and the
  "Porting the unmerged branches" section, moved out on 2026-11-13 when this file was given
  fixed sections. Record:
  [roadmap-archive/handoff-2026-11-13.md](roadmap-archive/handoff-2026-11-13.md).
- **Handoff notes, 14 November 2026**: the pipeline scope bug's Next session items and
  Later line, closed by its fix, PR #160
  ([PM-038](postmortems/PM-038-pipeline-scope-field-nothing-read.md)), and the
  empty-selection bug's, closed by PR #161.
  Record: [roadmap-archive/handoff-2026-11-14.md](roadmap-archive/handoff-2026-11-14.md).
- **Handoff notes, 15 November 2026**: #52's Next session item, closed when it merged as
  PR #165. Record: [roadmap-archive/handoff-2026-11-15.md](roadmap-archive/handoff-2026-11-15.md).
- **Release versioning and v1.4.0** (2026-11-15): three-number semantic versions tagged
  `vX.Y.Z` ([decision 19](decisions/19-release-versioning.md)), the version in
  `backend/version.py` and shown in Settings, and the `release` skill
  (`.claude/skills/release/SKILL.md`). v1.4.0 carries M11 Tier 1 to 3 and the fixes since
  `Version-1.3.0`.
- **v1.5.0** (2026-11-15): the Compare page, #130 (PRs #169 to #172), opening it from an
  image's own page (#173), and the selection toolbar's wrap fix (#174).
- **M11 — Open enhancement issues** (2026-11-13 to 2026-11-15, PRs #157 to #172): caption
  clearing, re-captioning with the existing caption, light mode, the three caption helpers and
  the Compare page. #129 became M12; #48 waits on its reporter, under Waiting. Record:
  [roadmap-archive/m11-open-enhancements.md](roadmap-archive/m11-open-enhancements.md).
- **Handoff notes, 18 November 2026**: the Next session block of 2026-11-15, closed when
  #129 was designed. Record:
  [roadmap-archive/handoff-2026-11-18.md](roadmap-archive/handoff-2026-11-18.md).
- **Handoff notes, 19 November 2026**: the Next session block of 2026-11-18 (phase 1 done),
  closed when phase 2 started with PR #183. Record:
  [roadmap-archive/handoff-2026-11-19.md](roadmap-archive/handoff-2026-11-19.md).
- **Handoff notes, 5 December 2026**: the Next session blocks of 2026-12-05, closed when
  phase 4 was planned and when 4a went to review. Record:
  [roadmap-archive/handoff-2026-12-05.md](roadmap-archive/handoff-2026-12-05.md).
- **Handoff notes, 6 December 2026**: the Next session block of 2026-12-05 (4a in review),
  closed when #198 merged and 4b went to review. Record:
  [roadmap-archive/handoff-2026-12-06.md](roadmap-archive/handoff-2026-12-06.md).
- **Handoff notes, 7 December 2026**: the Next session block of 2026-12-06 (5a in review),
  closed when 5b was planned. Record:
  [roadmap-archive/handoff-2026-12-07.md](roadmap-archive/handoff-2026-12-07.md).
- **Handoff notes, 8 December 2026**: the Next session block of 2026-12-07 (5b-2 in
  review), closed when #207 merged and 5b-3 went to review. Record:
  [roadmap-archive/handoff-2026-12-08.md](roadmap-archive/handoff-2026-12-08.md).
- **Handoff notes, 9 December 2026**: the Next session block of 2026-12-08 (context meter
  built), closed when #212 merged and the five doc splits went to review. Record:
  [roadmap-archive/handoff-2026-12-09.md](roadmap-archive/handoff-2026-12-09.md).
- **Handoff notes, 10 December 2026**: the Next session block of 2026-12-10 (six fixes in
  review), closed when #221 merged, and its successor, closed when #222 merged and the doc
  corrections went to review. Record:
  [roadmap-archive/handoff-2026-12-10.md](roadmap-archive/handoff-2026-12-10.md).
- **Executed doc splits** (2026-12-09): the history of every split carried out from
  `pending-splits.md`'s queue, moved out of that file when it went over budget. Record:
  [roadmap-archive/splits-executed.md](roadmap-archive/splits-executed.md), its splits
  before 2026-11-14 in
  [roadmap-archive/splits-executed-2026-11.md](roadmap-archive/splits-executed-2026-11.md).
