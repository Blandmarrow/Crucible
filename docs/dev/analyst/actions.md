# Actions

Phase 4 of the analyst (M12): a reply can end with a `crucible-actions` block, and each line
becomes an action on a finding's images, a filter the chat numbered or images it numbered,
that runs only when the user confirms it, after a snapshot unless the user's setting says
not ([action-lifecycle.md](action-lifecycle.md) § The snapshot setting) or the action has its
own Undo. This file covers the block and its parser, which actions are kept, scopes, the
`chat_actions` table, and the registry. Preview, confirm, inline execution, reject, undo,
and the snapshot setting are [action-lifecycle.md](action-lifecycle.md), the `analyst_action`
job and the startup sweep are [action-job.md](action-job.md), and the card that confirms an
action is [action-card.md](action-card.md). The user's rulings, and why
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
([content-group-actions.md](content-group-actions.md)), and Decision 25 Step 12 added
`recaption` with its own `crucible-recaption` multi-line block. What each action does is in [action-kinds.md](action-kinds.md) (caption, recaption, check, and label
actions), [action-image-jobs.md](action-image-jobs.md) (score, rejects, folder moves, duplicate delete, and
upscale), and [caption-edits.md](caption-edits.md) (caption edits); this file is the machinery they share.

## Where things live

- `backend/services/analyst_actions/`: `contracts.py` (`Scope`, `Action`, `Outcome`,
  shared scope helpers), `registry.py` (`ACTIONS`, `offered`, `prompt_section`),
  `parser.py` (`parse`, `parse_with_dropped`, `store`), and per-family handler modules
  (`quality_actions.py`, `file_actions.py`, `caption_actions.py`, `vision_actions.py`,
  `label_actions.py`, `upscale_actions.py`, `threshold_actions.py`), re-exported by
  `__init__.py`. The lifecycle handlers (`lifecycle.py`) are in
  [action-lifecycle.md](action-lifecycle.md), and the `analyst_action` job (`jobs.py`:
  `_job`, `_attempt`, `settle_after_job`, `mark_interrupted`) is in
  [action-job.md](action-job.md).
- `backend/models/chat.py::ChatAction`, migration `e3a7c5d1f9b2`; its scope columns
  (`scope_kind`, `scope_refs`, `arg`, a nullable `finding_id`), migration `f3a9c7e5b2d4`;
  its second quoted argument `arg2`, migration `a4c8e2f6b9d1`.
- `backend/services/analyst_refs.py`: `resolve_filter` and `resolve_images`, which a filter or
  image scope resolves through ([refs.md](refs.md)).
- `frontend/src/api/chats.ts`: `stripBlocks`, the `Action` types and API calls (the confirm
  card `ActionList.tsx` is [action-card.md](action-card.md)).
- `backend/schemas/chat.py`: `ActionOut` (on every `ChatMessageOut` as `actions`, with a
  computed `title` at `count_at_proposal`) and the manifest's `actions_offered`.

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
  finding's images and acted on the filter instead. Shared scope notation is declared once
  at the top of `prompt_section`, and non-finding actions (`look_for`) use `filter:N` /
  `all` in their syntax examples rather than finding placeholders.
- **On-demand guides for separate fenced-block DSLs (`tools=True`):** when tools are
  offered, `prompt_section` replaces the full `crucible-recaption` and
  `crucible-content-groups` blocks with a compact topic index pointing to
  `get_guide(topic)` (`backend/services/analyst_guides.py`); when `tools=False`, the full
  inline blocks remain so unprobed models still have exact syntax.

```text
score stale_scores
```

**The model names an action and a scope (a finding id, a numbered filter or image list from
this chat, or `all`, plus quoted arguments where the action takes them) — never a path, a raw
filter spec, or SQL.** For a finding scope, the action uses the finding's own `filter_spec`
(the user's ruling 3). The parser is forgiving about form and strict about meaning, as the
notes parser is:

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
  Between two numbers the separator is a comma or a space and **never nothing**: with an
  optional separator, `\d{1,6}` twice in a row can split one run of digits every way, and
  101 numbers took minutes to refuse before the test caught it.
- **`all`** (batch E, ruling 6), every image in the dataset, tried before the bare finding
  id so it never reads as one. It always resolves, to the empty filter, so it needs no
  tool: a model without tools can name it.
- **`set_threshold <name> <number>`** (Decision 25 Step 16), parsed by its own linear-time
  `_THRESHOLD_RE` inside `crucible-actions` for the five score-derived quality thresholds
  (`blur_threshold`, `noise_threshold`, `uniformity_threshold`, `watermark_threshold`,
  `nsfw_threshold`, accepting short names such as `blur` or `watermark`, colons/equals, and
  optional quotes), storing `scope_kind="threshold"` with `scope_refs={"setting_key", "value"}`.
  `duplicate_threshold` is dropped with a privacy-safe hint to change it in Settings and
  re-run Technical scoring.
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

**Dropped and adjusted lines are recorded, not silent (Decision 25 Step 3).**
`parse_with_dropped` (and `analyst_content_groups.parse_and_prepare_with_dropped`) classify
every malformed, unoffered, or unresolved line in linear time into privacy-safe fixed reasons
(never echoing label names, caption strings, or group names) and `store` saves up to
`MAX_DROPPED_ACTIONS` (10) on `ChatMessage.dropped_actions` — including blocks written when
`numbers` or an action is off, and `partial: true` adjustment entries when an `images:` list
or `examples:` field skipped unissued or gone image numbers alongside live ones.
The frontend shows them under the reply (`chat-dropped-actions`, distinguishing "could not be
used" from "was adjusted"), and `_history` includes them in a `[Crucible note: ...]` line on
the next turn.

**The stored reply keeps its block**, and the frontend's `stripBlocks` hides all four
fences (`crucible-notes`, `crucible-actions`, `crucible-content-groups`, and
`crucible-recaption`) from the displayed text, even mid-stream. The backend has no
stripper: it shows no reply.

## Scopes

Batch D's ruling 2: a line may name a finding, a filter the chat numbered, or images it
numbered, and each action declares which it takes (`Action.scopes`). `Scope` carries what
was named and, once resolved, the finding, the filter's spec or the image ids; `_resolve`
works it out again each time from the row, through `analyst_refs`, so a number means only
what this chat gave out ([refs.md](refs.md)).

- **Stored only when it resolves.** A filter number the chat never gave out is dropped, and
  so is an image list none of which is still in the dataset. Of a list, only the numbers
  that resolve are kept, sorted, so the card never names one the chat did not give out; any
  skipped unissued or gone image numbers are recorded as a `partial: true` adjustment note on
  `dropped_actions` (via `analyst_refs.issued_image_numbers`, same for `examples:` in
  `crucible-content-groups`), while one gone later drops out of the ids then and the card
  shows the count. A line that repeats another once cleaned (`"Keep"` and `"keep"`, images
  4,7 and 7,4) makes one card without duplicating the adjustment note.
- **Out of date** when it no longer resolves: a finding gone, a filter number gone from
  the chat, or no image left. A filter that matches nothing is out of date the same way
  an empty finding is.
- **Pinned to exactly its images.** An action that takes more than a finding adds a
  `scope_key` (`_ids_key` of its ids) to its `detail` — for non-finding scopes, and for
  finding scopes too unless `Action.pin_finding` is `False` (`score` and `check_captions`,
  whose finding cards act on whatever matches when the job runs) — so confirm refuses a
  filter whose images changed while its count stayed the same, and `_attempt` refuses one
  that changed after confirm, as the file actions pin theirs.
- **An action that takes only findings is unchanged**: its callables still get the
  `Finding` (`Action._x`), and its title is still `title(finding_id, n)`. One that takes
  more gets the `Scope`, and its title is `title(scope, n)`; `ActionOut.title` builds the
  scope from the row without resolving it.
- **Which actions take which scopes:** `score`, `check_captions`, and `recaption` take their
  findings (any finding for `recaption`), a filter or fixed image set, images, or `all`
  (Decision 25 Steps 10 and 12; `recaption` uses its own `crucible-recaption` block storing
  `prompt` and optional `style` inside `scope_refs`); `move_to_rejects` takes
  its flag findings, a filter/set, or images (deliberately not `all`), and `upscale` takes
  `low_resolution`, a filter/set, or images; `delete_duplicate_copies` and
  `caption_uncaptioned` stay finding-only. `move_to_folder`, label actions, and caption edits
  take any finding, a filter/set, images, or `all`. `look_for` takes a filter/set, images, or
  `all`, and no finding (batch G's ruling 17). `update_content_groups` uses its own
  `content_groups` scope (`scope_refs={"ops": [...]}`) parsed from `crucible-content-groups`
  blocks ([content-group-actions.md](content-group-actions.md)). `set_threshold` uses
  `scope_kind="threshold"` (`scope_refs={"setting_key": …, "value": …}`, `needs={"numbers"}`,
  offered even without tools; [action-kinds.md](action-kinds.md) § `set_threshold`). An action may set
  `preview_filter` to narrow "Show images" on a filter/`all` card to its eligible subset
  (`in_rejects: False` for `move_to_rejects`, `caption_match: "needs_check"` for
  `check_captions`).

## The registry

`ACTIONS` is closed, like `analyst_tools.TOOLS`. An `Action` holds the findings it takes, its
words for the prompt, its card title, and six functions: `scope_count` and `scope_ids`
(default: the finding's filter, through `backend/services/image_filters.py`'s
`_apply_image_filters` and `_ordered_ids_query` — `image_filters.py` itself imports
`look_for_service` and `content_groups_service` inside its builders to stay off the
`look_for_service` → `chat_runner` import cycle), `choices`, `detail`, `refusals` and `execute`.
**`execute` calls the service the UI's own route calls**, never a parallel path.

- **`detail`** is pinned: confirm compares it with the one the card sent; at job time,
  `_attempt` verifies the image set through `scope_key` where pinned, and each action's
  `execute` re-checks its own action-specific part (`score` re-computes `checks` on finding
  scopes, `check_captions` compares `options_key`, `move_to_rejects` compares `folders` and
  `ids_key`, `delete_duplicate_copies` compares its plan and `ids_key`) and fails with
  nothing done when it differs (`_changed`). Its `notes` are sentences the card shows as they
  are, so the card needs no case per action. A file action's `detail` also carries `ids_key`,
  a fingerprint of exactly which images (`_ids_key`): counts can stay the same while the
  images change, as when a re-score between confirm and the job makes Keep best keep another
  image.
- **`refusals`** are the action's own reasons it cannot run now, beside the shared ones.
  Preview lists them, and confirm answers the first as a 409 with the row left pending.
- **`clean_arg`** accepts or drops a line's quoted argument at `store`, and an action
  without one drops a line that has one; **`clean_args`** does both of an action that takes
  two (batch E), and an action without it drops a line with a second. **`arg_hint`** is the
  prompt's sentence on writing them; **`fold_args`** says whether two lines whose arguments
  differ only in case are one card (label names, yes; caption text and folder paths, no).
  **`needs`** names privacy categories that must be on for the prompt to offer the action: a
  label name is a tag, so the label actions need Tags, the caption edits need Captions or
  Tags, and `move_to_folder` needs File names (`offered(privacy)`).
- **`inline`**, **`invalidates`** and **`undo`** (in-request execution, sidecar writes and
  rollback, and `chat_action_changes`-backed Undo) live in
  [action-lifecycle.md](action-lifecycle.md) § Inline execution and Undo.

Each action's own rules live in [action-image-jobs.md](action-image-jobs.md) (`score`,
`move_to_rejects`, `move_to_folder`, `delete_duplicate_copies`, `upscale`) and
[action-kinds.md](action-kinds.md) (`caption_uncaptioned`, `recaption`, `check_captions`, labels).

## Tests

`backend/tests/test_chat_actions.py`: the parser (forgiving forms, the malformed corpus, a
repeated line, other fences, the count cap, a long run of spaces read in linear time); an
actions reply storing pending actions, with the prompt section and `actions_offered`;
nothing offered or stored with `numbers` off; only active findings the reply saw kept; and
a cut-off reply proposing nothing.

`backend/tests/test_chat_label_action.py` covers scopes and the parser's new forms: the
quoted name and the three scopes read, the malformed forms dropped, long runs of spaces read
in linear time; only numbers the chat gave out kept, and an image list keeping its live
numbers; the label actions offered only with Tags on. The label actions' own tests are in
[action-kinds.md](action-kinds.md) § Tests.

Preview, confirm, snapshot and lifecycle tests are in
[action-lifecycle.md](action-lifecycle.md) § Tests, each action's own rules are tested in
[action-kinds.md](action-kinds.md) § Tests and
[action-image-jobs.md](action-image-jobs.md) § Tests, and dropped/adjusted action feedback is tested
in `backend/tests/test_analyst_memory_feedback.py`.
