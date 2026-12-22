# Actions

Phase 4 of the analyst (M12): a reply can end with a `crucible-actions` block, and each line
becomes an action on a finding's images, a filter the chat numbered or images it numbered,
that runs only when the user confirms it, after a snapshot unless the user's setting says
not (§ The snapshot setting) or the action has its own Undo. This file covers the block
and its parser, which actions are kept, scopes, the `chat_actions` table, the registry,
preview, confirm, reject and undo, and the snapshot setting. The `analyst_action` job and
the startup sweep are [action-job.md](action-job.md), and the card that confirms an action
is [action-card.md](action-card.md). The user's rulings, and why
this is a block and not a tool, are [decision 21](../decisions/21-dataset-analyst-phases.md)'s
amendment of 2026-12-05; the notes block this one is
modelled on is [proposals.md](proposals.md); the context that lists the findings is
[chat.md](chat.md); the family hub is [../analyst.md](../analyst.md).

4a built the backend with one action, `score`, and 4b the card. 4c added the two file
actions, `move_to_rejects` and `delete_duplicate_copies`, under the user's rulings 6 to 9;
4d added `caption_uncaptioned` under rulings 10 to 13, and 5b-4 `check_captions` under
the user's rulings 15 and 16 of 2026-12-08. Batch D2 added filter and image scopes and the
two label actions, `add_label` and `remove_label`, under decision 21's batch D amendment;
batch E1 a second quoted argument, the `all` scope and `replace_text`, the first caption
edit, and E2 the trigger words and `merge_tags`; Decision 24 Stage 4 added
`update_content_groups` with its own `crucible-content-groups` block
([content-group-actions.md](content-group-actions.md)). What each action does is in [action-kinds.md](action-kinds.md), and the caption edits
in [caption-edits.md](caption-edits.md); this file is the machinery they share.

## Where things live

- `backend/services/analyst_actions.py`: the parser, `ACTIONS`, `prompt_section`, `store`,
  `preview`, `confirm`, `reject`, `undo`, the job (`_job`, `_attempt`), `settle_after_job`
  and `mark_interrupted`. The cancel route in `backend/routers/jobs.py` and
  `JobQueue._after_terminal` call `settle_after_job`.
- `backend/services/caption_setup.py`: the server's reader of the Captioning page's saved
  setup, the style per model and the models a card offers, for `caption_uncaptioned`.
- `backend/models/chat.py::ChatAction`, migration `e3a7c5d1f9b2`; its `snapshot` column and
  `ThresholdSettings.analyst_snapshot_before_action`, migration `e8b2d6f4a1c7`; its scope
  columns (`scope_kind`, `scope_refs`, `arg`, a nullable `finding_id`) and
  `ChatActionChange` (table `chat_action_changes`), migration `f3a9c7e5b2d4`; its second
  quoted argument `arg2`, migration `a4c8e2f6b9d1`.
- `backend/services/analyst_refs.py`: `resolve_filter` and `resolve_images`, which a filter or
  image scope resolves through ([refs.md](refs.md)).
- `backend/routers/chats.py`: `GET /chats/{id}/actions/{aid}/preview`,
  `POST …/confirm` with `{expected_count, choice, detail, snapshot}` (§ The snapshot
  setting) and an optional `label` for the job, and `POST …/reject` and `…/undo`.
- `frontend/src/components/chat/ActionList.tsx`: the card; the types, calls and `stripBlocks`
  are in `frontend/src/api/chats.ts`.
- `backend/schemas/chat.py`: `ActionOut` (on every `ChatMessageOut` as `actions`, with a computed
  `title` at `count_at_proposal`),
  `ActionPreviewOut`, `ChoiceOut`, `ActionConfirm`, and the manifest's `actions_offered`.

## The block

`prompt_section` writes the format from the registry, so the prompt can never offer an
action the parser does not know: one action and one finding id per line, at most
`MAX_ACTIONS` (5). Three of its lines came from D4's trials, and a fourth from E3's
([trial-results.md](trial-results.md) § Observations):

- **Filter and image scopes only with tools** (`tools=`): without them nothing gives out a
  number, so each action takes its findings alone, and a label action's example names one.
- **"An action is not a tool"**, in every section: a model wrote `add_label` as a tool call.
- **A label hint**, with tools and a label action offered: `count_images` with a labels
  filter numbers a label's images, which `breakdown` by label does not.
- **A finding the user names is written as its id**, with tools and an action that takes
  more than findings: after batch E added four lines naming `filter:3`, Qwen 4 counted a
  finding's images and acted on the filter instead.

```text
score stale_scores
```

**The model names an action and a finding, nothing else**: never a path, a filter or SQL. An
action's scope is the finding's own `filter_spec` (the user's ruling 3). The parser is
forgiving about form and strict about meaning, as the notes parser is:

- **Forgiving**: case, a list marker, a colon after the action, and the finding written
  bare, as `finding:id`, or as `[[finding:id]]` (a model that has just cited findings
  that way writes them that way here too). An action's `_` also matches a space or a
  hyphen, so "move to rejects" reads as `move_to_rejects`.
- **Strict**: an unknown action, extra words after the finding, or a line with no finding
  is dropped. A repeated line is kept once.
- **A filter or image numbers** (batch D2) instead of a finding: `filter:3` or
  `[[filter:3]]`, and `images:4,7,12` (or `image:4`, commas or spaces) or a run of
  `[[image:N]]` chips, at most `MAX_SCOPE_IMAGES` (100) numbers; a longer list drops the
  whole line rather than cutting it. A quoted argument may come first, straight or curly
  quotes, up to 64 characters with no quote inside: `add_label "needs review" filter:3`.
  A second may follow it (batch E), and may be empty: `replace_text "cat" "" all`. It
  starts with a quote, so it never puts a second run of spaces beside the first's.
- **`all`** (batch E, ruling 6), every image in the dataset, tried before the bare finding
  id so it never reads as one. It always resolves, to the empty filter, so it needs no
  tool: a model without tools can name it.
  Between two numbers the separator is a comma or a space and **never nothing**: with an
  optional separator, `\d{1,6}` twice in a row can split one run of digits every way, and
  101 numbers took minutes to refuse before the test caught it.
- **Linear in the line's length.** The reply is a model's text, so it is not trusted, and
  stdlib `re` holds the GIL. `_line_re` and `_bare_re` never put two patterns that both
  match spaces side by side: `\s*(?::\s*|\s+)` tried a run of spaces at every split, and
  took 13.6 s on 40,000 of them (measured 2026-12-09), with the whole server stopped. The
  notes parser's `_TEXT` was measured the same day and is linear as written.
- **One exception to the strict rule (ruling 17, 4e)**: an action named alone is read as its one
  finding when it takes exactly one, so `caption_uncaptioned` reads as `uncaptioned` and
  `delete_duplicate_copies` as `duplicates`. Gemini 2.5 Flash wrote the bare name in the
  trials ([trial-results.md](trial-results.md) § Observations). An action that takes several findings
  named alone is still dropped, since which was meant would be a guess. The prompt asks for
  the id even when there is only one.

`backend/tests/fake_llm.py`'s `actions` and `actions-malformed` presets are the corpus: two
good lines in two forms, and five lines that must all come to nothing.

## Which actions are kept

`chat_runner._finish` calls `analyst_actions.store` beside `note_proposals.store`, each in its
own `try`, only for a reply that ended `complete` with no `error_kind`: a cut-off reply may
hold half a block. A parsed line is stored as a pending action only when all of these hold:

- the reply's prompt offered the action (`context_manifest.actions_offered`);
- the action takes the finding (`Action.findings`; an action with none of its own, such as
  a label action or a caption edit, takes any);
- **the finding is in the reply's own `findings_summary`**, what its context showed. The
  column is NULL when the `numbers` category is off, and then the prompt leaves the action
  section out and `actions_offered` is empty, so nothing is stored;
- the finding is still active and selects images: a dismissed finding is one the user has
  said is fine as it is.

`count_at_proposal` is the action's own count of its scope then, never `finding.count`: a
duplicates finding counts groups, and its action deletes copies.

**The stored reply keeps its block**, and the frontend's `stripBlocks` hides both fences
from the displayed text, even mid-stream. The backend has no stripper: it shows no reply.

## Scopes

Batch D's ruling 2: a line may name a finding, a filter the chat numbered, or images it
numbered, and each action declares which it takes (`Action.scopes`). `Scope` carries what
was named and, once resolved, the finding, the filter's spec or the image ids; `_resolve`
works it out again each time from the row, through `analyst_refs`, so a number means only
what this chat gave out ([refs.md](refs.md)).

- **Stored only when it resolves.** A filter number the chat never gave out is dropped, and
  so is an image list none of which is still in the dataset. Of a list, only the numbers
  that resolve are kept, sorted, so the card never names one the chat did not give out; one
  gone later drops out of the ids then, and the card shows the count. A line that repeats
  another once cleaned (`"Keep"` and `"keep"`, images 4,7 and 7,4) makes one card.
- **Out of date** when it no longer resolves: a finding gone, a filter number gone from
  the chat, or no image left. A filter that matches nothing is out of date the same way
  an empty finding is.
- **Pinned to exactly its images.** An action that takes more than a finding adds a
  `scope_key` (`_ids_key` of its ids) to its `detail`, so confirm refuses a filter whose
  images changed while its count stayed the same, and the job refuses one that changed
  after confirm, as the file actions pin theirs.
- **An action that takes only findings is unchanged**: its callables still get the
  `Finding` (`Action._x`), and its title is still `title(finding_id, n)`. One that takes
  more gets the `Scope`, and its title is `title(scope, n)`; `ActionOut.title` builds the
  scope from the row without resolving it.
- **In D only the label actions and `upscale` take filter and image scopes** (ruling 2); the
  five earlier actions stay on findings, since `move_to_rejects` and the duplicate delete
  depend on their finding. The caption edits take `all` (batch E), and so do the label
  actions since E3's trials, where a model asked to act on "every image" wrote `all` for
  one. `look_for` takes a filter, images or `all`, and no finding (batch G's ruling 17).
  `update_content_groups` uses its own `content_groups` scope (`scope_refs={"ops": [...]}`)
  parsed from `crucible-content-groups` blocks
  ([content-group-actions.md](content-group-actions.md)).

## The registry

`ACTIONS` is closed, like `analyst_tools.TOOLS`. An `Action` holds the findings it takes, its
words for the prompt, its card title, and six functions: `scope_count` and `scope_ids`
(default: the finding's filter, through `routers/images.py::_apply_image_filters` and
`_ordered_ids_query`, imported late as the captions tool does), `choices`, `detail`,
`refusals` and `execute`. **`execute` calls the service the UI's own route calls**, never a
parallel path.

- **`detail`** is pinned: confirm compares it with the one the card sent, and `execute`
  works it out again on the scope the snapshot saw and fails with nothing done when it
  differs (`_changed`). Its `notes` are sentences the card shows as they are, so the card
  needs no case per action. A file action's `detail` also carries `ids_key`, a fingerprint
  of exactly which images (`_ids_key`): counts can stay the same while the images change,
  as when a re-score between confirm and the job makes Keep best keep another image.
- **`refusals`** are the action's own reasons it cannot run now, beside the shared ones.
  Preview lists them, and confirm answers the first as a 409 with the row left pending.
- **`clean_arg`** accepts or drops a line's quoted argument at `store`, and an action
  without one drops a line that has one; **`clean_args`** does both of an action that takes
  two (batch E), and an action without it drops a line with a second. **`arg_hint`** is the
  prompt's sentence on writing them; **`fold_args`** says whether two lines whose arguments
  differ only in case are one card (label names, yes; caption text, no). **`needs`** names
  privacy categories that must be on for the prompt to offer the action: a label name is a
  tag, so the label actions need Tags, and the caption edits Captions or Tags
  (`offered(privacy)`).
- **`inline`** runs the action inside confirm's request, with no job and no snapshot
  (`snapshot="never"`): for label and caption actions, the claim, the work, its change
  records and the outcome commit together, so a failure rolls all of it back and leaves the
  card pending; for `content_groups`, `_run_inline` commits the claim first
  (`committed_claim`) to release SQLite's write lock before `execute` acquires
  `dataset_lock` ([content-group-actions.md](content-group-actions.md) § Inline execution,
  lock order, and save-first `partial`). For work of
  milliseconds that the one-worker queue would hold behind a long caption job. Files go
  last (batch E): `Outcome.sidecars` are written after every row is staged and flushed,
  just before the commit, so a failed write still leaves the card pending; then
  `_after_inline` refreshes the stats of an action whose **`invalidates`** is "captions",
  outside the transaction, since `refresh_stats` commits on its own. A failure after the
  write puts the files back (`_put_back`, from `Outcome.sidecars_before`). `invalidates`
  ("labels", "captions", or "content_groups", on `ActionOut`) is also what the card
  refreshes. A resolved `Scope` carries `cache`, so work one
  request repeats (the count, the detail, the ids) is done once.
- **`undo`** reverses exactly what the action recorded in `chat_action_changes` (ruling 4):
  one row per change, with no foreign key to the image or the label, as the labels mirror
  has none. An action with one offers Undo once it is `done` or `partial`
  (`ActionOut.undoable`). It may return `_sidecars`, written as `inline`'s are, before the
  undo's commit.

Each action's own rules, `score`, `move_to_rejects`, `delete_duplicate_copies`,
`caption_uncaptioned` and `check_captions`, are in [action-kinds.md](action-kinds.md).

## Preview, confirm, reject and undo

**Preview** answers what confirming would do now: the title, the count, the finding's
`filter_spec` for "Show images", the choices, the detail, the versioning mode, whether a
snapshot will be taken (`snapshot`), and the refusals. It changes nothing; a finding gone
since reads `stale: true`.

**Confirm** runs in this order. Every refusal leaves the row `pending`, except the
two that make it `stale`:

1. A finding gone since (fixed, dismissed, no longer computed) makes the row `stale`, 409.
2. The choice: every key the card asked for, each value one the server offered, a missing
   one filled from its default; anything else is a 422. That includes a choice that has
   gone since the card was shown (Keep best after the last scored group went). The status
   makes no difference to the card, which reloads its preview after any answer
   (`onSettled` in `ActionList.tsx`), so the M12 review's request for a 409 here was dropped.
   Exception: for `content_groups`, a changed `detail` (fingerprint or grouping ID) is
   checked and returned as 409 **before** the choice check, so a concurrent manual edit
   never surfaces as 422.
3. The snapshot plan (§ The snapshot setting): a `snapshot` other than the one the card
   sent is a 409 (`SNAPSHOT_CHANGED_MSG`). With a snapshot planned, versioning off is a 409
   (`VERSIONING_OFF_MSG`, or `VERSIONING_OFF_ALWAYS_MSG` for the action that always takes
   one); so is a busy dataset (`ensure_not_busy`), and so is an earlier action like this one
   still in flight (`IN_FLIGHT_MSG`, [action-job.md](action-job.md) § Two actions on one finding). The preview lists all
   three.
4. The recount: none left makes the row `stale` (except `content_groups`, where a zero
   count returns 409 and leaves the card `pending` so the refreshed preview explains why);
   over `SELECT_ALL_ID_CAP` is refused, never
   cut short; **a count other than `expected_count` is a 409** naming both, so the user never
   confirms a number that is no longer true. Then the action's own `refusals`. **So is a `detail` other than the one the card
   sent** (the checks a score runs): a count can stay the same while the scope gains the
   score that turns on another check, and a check the card did not list never runs. The
   field is optional in the schema, and the card always sends it.
5. **The claim**, `pending` to `running` with a conditional `UPDATE`, as
   `note_proposals._claim` does. The row is the idempotency key: a double click or a second
   pane gets the 409, and the action runs once.
6. An `analyst_action` job is created with the choice, the `detail` the card showed and the
   snapshot plan in its config, the plan and the job's id stored on the row, and enqueued. Its label is the request's `label`,
   or "Analyst: " and the card's title; the card sends none.

**Reject** marks a pending action `rejected`. **Undo** puts a rejected one back to pending.
On a `done` or `partial` action with its own `undo`, it claims the row to `undone` and runs
that undo once behind the busy guard (in the same transaction for label and caption actions;
for `content_groups`, the claim commits first under `committed_claim` and the saved-config
restore and regrouping commit in separate steps inside `dataset_lock`). Any other action that
ran has no undo in the chat: its snapshot on the Versions page is the undo.

**Preview** also returns the card's thumbnails (`sample_ids`: the first 12 images, or all of
an image scope, which "Show images" cannot open), `scope_words` for a filter or image scope
("filter 3"), and `undo`, whether the action has its own. `_sample_ids` reads the 12 with a
`LIMIT` rather than the full id list, since every pending card previews again whenever any
job ends; past the id cap the card still shows them. An action with its own `scope_ids`
reads its own list.

### The snapshot setting

Ruling 5 of 2026-12-10 and decision 21's batch D amendment, ruling 1.
`ThresholdSettings.analyst_snapshot_before_action` ("Take a snapshot before each action" in
Settings → Analyst, on by default) decides whether an action takes one. `Action.snapshot`
says how it reads the setting: `"setting"` follows it, `"always"` ignores it, which only
`delete_duplicate_copies` sets, as the one action that deletes files, and `"never"` is for an
action with its own Undo, or for one that changes no image (`Action.changes_images` False:
`look_for`, whose card says so rather than blaming the setting). `_snapshot_options` works
out the plans Confirm may send.

**An action can ask** (batch D's ruling 7). `Action.asks` names a choice value that
overwrites the originals (`("mode", "replace")` on `upscale`); with the setting off, that
value has two plans, a snapshot or none, and the card shows a button for each with neither
a default. Preview returns `snapshot_key` and a plan list per value of that choice
(`snapshot_plans`), and `snapshot_refusal` for a value whose one plan is a snapshot while
versioning is off, since which value is picked is the card's. Confirm refuses a request that
sends no plan where there are two ("Pick whether to take a snapshot first").

- **Pinned at confirm.** The plan goes to the job as `_job(..., snapshot=)`, and in its
  config and on the row (`ChatAction.snapshot`) for the record; the job never reads the
  setting. A setting flipped while the job waits changes nothing. One value reaches both
  `_attempt` and `_run`'s forced-stop wording, so they cannot disagree.
- **The card sends the plan back** (`ActionConfirm.snapshot`), as it sends `detail`, so an
  action never runs with or without a snapshot the card did not say.
- **With no snapshot planned, the versioning-off refusal lifts**, in confirm and again in
  the job.
- **The row's `snapshot` words the endings.** `settle_after_job`, `mark_interrupted` and a
  forced stop (`STOPPED_NO_SNAPSHOT_MSG`) read it: with no snapshot there is none to send
  the user to. NULL, on a row confirmed before the setting existed, reads as a snapshot
  taken. The sweep's mark of work not begun is the snapshot's id where one was planned,
  and the job's `started_at` where none was ([action-job.md](action-job.md) § The job, the startup sweep paragraph).

## Tests

`backend/tests/test_chat_actions.py`: the parser (forgiving forms, the malformed corpus, a
repeated line, other fences, the count cap, a long run of spaces read in linear time); an actions reply
storing pending actions, with the prompt section and `actions_offered`; nothing offered or
stored with `numbers` off; only active findings the reply saw kept; a cut-off reply proposing
nothing; confirm taking the snapshot before the score job is asked for; a double confirm
running once; every refusal leaving the action pending, and a finding gone since making it
stale; a finding fixed while the job waits ending it stale with no snapshot; a failed
snapshot running nothing, and the snapshot asked for complete and marked as the analyst's;
a refusal from the action keeping the snapshot; the checks and the pre-selected model per
finding; checks that changed since the card refused; a score job that queues nothing ending
the action stale; a queued action cancelled, and versioning turned off while it waits; not
retryable; the startup sweep, with and without a snapshot; a chat deleted while its job waits; and the analyst snapshot
read back from the versions routes; confirm refusing checks that changed since the card; and
confirm taking a label for its job. The score job itself is replaced by a recorder there,
since a real one would load models.

`backend/tests/test_chat_action_snapshot.py` covers the setting: on by default; off, an
action running with no snapshot and versioning off; the duplicate delete snapshotting
anyway, and refused with versioning off; a setting changed since the card refused; the job
keeping the plan confirm pinned in both directions; the settle wording for an action with
none, and the sweep's for every kind of row; a chat deleted as a no-snapshot job starts,
running nothing; and a forced stop saying there is no snapshot.

`backend/tests/test_chat_label_action.py` covers scopes and the parser's new forms: the
quoted name and the three scopes read, the malformed forms dropped, long runs of spaces read
in linear time; only numbers the chat gave out kept, and an image list keeping its live
numbers; the label actions offered only with Tags on. The label actions' own tests are in
[action-kinds.md](action-kinds.md) § Tests.

The tests for each action's own rules are in [action-kinds.md](action-kinds.md) § Tests.
