# M12 — Dataset analyst

**Status: archive (landed 2026-12-16).** *Record for the M12 line in the
[roadmap](../roadmap.md#landed).* Issue #129, under
[decision 21](../decisions/21-dataset-analyst.md). It was built on `feat/analyst` between
2026-11-18 and 2026-12-16, in PRs #178 to #270, each into that branch, and went to `main`
as one PR, #271, since by decision 21 nothing of it reached `main` until the whole feature
was done. It was archived in that PR, on the day it was opened; the PR itself records when
it merged. The subsystem's own record is `docs/dev/analyst.md` and the files it routes to.

The section as it stood when archived, word for word, but for two boxes: the last, ticked
here with its PR, and the follow-up batches', which is a file of its own beside this one,
since the two together passed the word budget. Its relative links have been rewritten for
this folder.

## The section

Issue #129, expanded on 2026-11-18 under [decision 21](../decisions/21-dataset-analyst.md).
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
  `docs/dev/analyst/actions.md`, `action-kinds.md` and `action-image-jobs.md`; rulings: decision 21's amendment of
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
- [x] Follow-ups from the review of 2026-12-10 of what the chat sees and does, in eight
  batches, A to H, PRs #228 to #268 into `feat/analyst`, 2026-12-10 to 2026-12-16. The box
  as it stood, word for word, is in
  [m12-dataset-analyst-followups.md](m12-dataset-analyst-followups.md).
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
    ones (record: `docs/dev/analyst/action-job.md` § The job, `chat-history.md` § History,
    `sending.md` § Budgets; the user's three calls of 2026-12-16 on findings 5, 7 and 8 are
    in the PR): PR #270 into `feat/analyst`, 2026-12-16.
- [x] The final PR from `feat/analyst` to `main`, with the user docs complete, after the
  final review above: `qa-smoke`, and archive M12 into one Landed line: PR #271, opened
  2026-12-16.
