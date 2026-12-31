# Note proposals

Phase 2d of the analyst (M12): a reply can end with a `crucible-notes` block, and each line
becomes a suggested change to the notes that the user accepts or rejects. Follow-up batch C
added two verbs to the same block: `set` for the dataset's goal, target resolution, caption
token limit or default licence, and `dismiss` for a health finding. This file covers the block's format and
parser, the `chat_proposals` table, accept, reject and undo, the settings and dismissals,
and the chat columns on the notes. The notes themselves are [notes.md](notes.md); the context that
numbers them is [chat.md](chat.md); the page that shows the suggestions is
[chat-ui.md](chat-ui.md); the family hub is [../analyst.md](../analyst.md).

## Where things live

- `backend/services/note_proposals.py`: the parser, `store`, `accept`, `reject`, `undo`.
- `backend/models/chat.py::ChatProposal`, migration `8f55ae96965a`; `finding_id`,
  `count_at_proposal` and `replaced_item_id` came with `c7e2a9f4d1b3`.
- `backend/routers/chats.py::act_on_proposal`: `POST /chats/{id}/proposals/{pid}/{action}`,
  where the action is `accept`, `reject` or `undo`, answering the `ProposalOut`.
- `frontend/src/components/chat/ProposalList.tsx`, and `stripBlocks` and `ASK_FOR_NOTES`
  in `frontend/src/api/chats.ts`.

## The block

The system prompt (`analyst_context.SYSTEM_PROMPT`) shows the model the format: one change
per line, inside a fenced block whose info string is `crucible-notes`.

```text
add decision: Dropped images under 768px; the LoRA trains at 1024.
edit preference 2: The trigger word zxc comes first.
remove open_item 3
```

The sections are `preference`, `decision`, `open_item` and `about_me`. The model may be a
small local one, so the parser is **forgiving about form and strict about meaning**:

- **Forgiving**: case, a list marker before a line (`-`, `*`, `1.`), a colon or a space
  after the section, `#` before a number, a plural or spaced section name ("Open items",
  "about me"), and a block whose closing fence never came.
- **Strict**: an unknown op or section, a number that is not digits ("three"), or an op with
  no text is dropped, never guessed at. A misspelt section is dropped rather than matched
  to the nearest one, since a wrong section is a wrong note. The section ends at a word
  boundary ("preferenceful" is no section), a number takes all its digits, and the text
  needs a separator and cannot be a bare colon: without those, `edit decision 23` with its
  text left out read as item 2 with the text "3".
- **A closing fence counts only at the start of a line**, so a ``` inside a note's text
  does not end the block and drop the lines after it.
- At most `MAX_PROPOSALS` (20) per reply, each text cut only at `MAX_TEXT_CHARS`, which is
  `notes_service.NOTES_CAP_MAX` (100,000): a note's only limit is its scope's cap, a
  setting, so a long text is kept whole and accept judges it (`notes.md` § The caps).

`backend/tests/fake_llm.py`'s `notes` and `notes-malformed` presets are the corpus: two
well-formed adds, and four lines that must all be dropped (a misspelt op, a word for a
number, junk, and an op with no text) in a block with no closing fence.

## Numbers mean what the reply was shown

An edit or a removal names an item by its number in the context's notes listing. **The
number is resolved against the reply's own `context_manifest.note_numbers`**, the numbering
that context showed, never against the notes as they are later: a note added or reordered
since would otherwise shift "remove open_item 3" onto a different note. `store` resolves
each number once, when the reply is stored, into `target_item_id`, and records the item's
text then as `target_text`, which is what the card shows struck out. A number past the end
of the numbering is dropped. With `notes` off for the chat, the numbering is empty, so only
adds survive.

## When proposals are stored

`chat_runner._finish` calls `note_proposals.store` only for a reply that ended `complete`
with no `error_kind`. A stopped reply or one cut off at Max tokens may hold half a block,
and a half block can still parse, so it proposes nothing. The proposals go in the same
commit as the reply. A failure while parsing is logged and leaves the reply without
proposals rather than failing the store.

**The stored reply keeps its block**, as the model wrote it, and the history sends it back
that way. Only the display hides it: `stripBlocks` in the frontend (which hides the actions block too) removes closed and
unclosed blocks alike, and while a reply is being written it also hides a last line that
starts a fence and has not yet reached its newline ("```crucible-no"), so a block does not
flash as text while it streams. A reply whose block held nothing readable, and no other
text, says so rather than showing an empty bubble.

## Accept, reject and undo

A proposal is `pending`, `accepted`, `rejected` or `stale`. Each action is one commit, and
**each starts by claiming the proposal** with a conditional `UPDATE … WHERE status = :from`
(`_claim`). SQLite's write lock serialises two requests at once (two panes on one chat, a
retry), and the second finds the status already moved and gets a 409. A plain read of the
status first let two accepts both see `pending` and add the note twice. When the change
then fails, `_abandon` rolls back the claim with it. A rollback expires the session's
objects, so nothing after it reads the proposal's attributes; `stale` is written by id.

- **Accept** applies the change through `notes_service` with `actor="llm"` and the chat's
  id, on the user's say-so. An add creates the item (a decision is dated now, as the notes
  editor does), and the item's `source_chat_id` names the chat. An edit or a removal first
  checks that its target still exists, is live, belongs to this chat's dataset and **still
  reads `target_text`**; if not, the proposal turns `stale` and the request is a 409. The
  text check matters: the card shows `target_text` struck out, so accepting over a note
  reworded by hand since would replace text the user never reviewed. The notes' own rules
  still hold: past the size cap is a 422 and the proposal stays pending.
- **Reject** marks it `rejected`. Nothing else changes.
- **Undo** goes back to `pending`. On a rejected proposal it only changes the status. On an
  accepted one it reverses the change first, as the user: an add is removed, an edit put
  back to `applied_before`, a removal restored. **A note changed by hand since is not
  undone over the top**: undoing an add or an edit is a 409 when the note's text is no
  longer the proposal's.
  A restore keeps its own refusals (the cap, a newer dismissal of the same finding).

Removing a dismissal note un-dismisses its finding, as removing it by hand does. The card
says so on a pending removal of one, since the model sees the dismissal in its context and a
caption could argue for removing it; the card's refresh invalidates the health report.

## Settings and dismissals

Batch C's two verbs share the block, the parser loop, `_claim` and `_abandon`; the rulings
are decision 21's amendment of 2026-12-10, batch C.

```text
set goal: A LoRA of the character Pip, full body and close-ups.
set target_resolution: 1024
set caption_token_limit: 512
set license: CC-BY-4.0
dismiss tag_everywhere: The tag is the trigger word.
```

**The parser is strict about values.** A field is `goal`, `target resolution`, `caption
token limit` or `token limit`, or `licence`/`license` (with or without `default`), in any
spacing (`_FIELD_NAMES` maps the name to the column). A resolution is digits, optionally
`px`, inside `TARGET_RESOLUTION_MIN..MAX`; a token limit is digits, optionally `tokens`,
inside `CAPTION_TOKEN_LIMIT_MIN..MAX`. A goal past `GOAL_MAX_LEN` is
dropped rather than cut, since a cut goal says something else. A licence must normalise to
a `LICENSE_IDS` entry: free text, which `normalize_license` would keep as `other:`, is
dropped, since a model would invent one. `dismiss` names its finding as
`[[finding:id]]` or `finding:id` followed by a space or a colon, or as a bare id followed
by a colon only (`_DISMISS_RE`): without the colon, "dismiss duplicates found: ok" read as
the finding `duplicates` with the reason "found: ok". The reason is at most
`DISMISS_REASON_MAX` (500, the dismiss route's limit). There is no "clear" verb; clearing
stays a hand edit.

**The prompt offers only what the context shows** (`analyst_context.settings_prompt`): the
`set goal` example with `identity`, the other three lines and the licence list with
`numbers`, and no paragraph with neither, as the actions section needs `numbers`.

**A model proposes only what its context showed it** (`store`):

| Line | Kept only when |
|---|---|
| `set goal` | the manifest's `field_values` has `goal`: `identity` was sent, since the goal is in `_identity_section` |
| `set target_resolution`, `set caption_token_limit`, `set license` | `field_values` has the field: `numbers` was sent |
| `dismiss X` | X is in the reply's `findings_summary` (so `numbers` was sent) and is active now: in the report's `findings`, which holds a resurfaced finding too |

**The baseline is what the reply saw.** `build_context` records the fields its privacy
showed in `ContextManifest.field_values` (`_field_values`: `""` when unset, the resolution
and token limit as strings, a custom licence's full value, which is stored and never sent), and
`target_text` is that value, not the field's value when the reply ends. A hand edit while
the reply was written then makes the proposal stale at accept, where a baseline read at the
end would have adopted the edit and let accept overwrite it. A value equal to the one shown
is dropped, and so is a second line for the same field or finding (the first stands). A licence line also stores
`count_at_proposal`, the images with no licence of their own, which take the default
(`inheriting_count`), as an action stores its count.

**The default licence is in the numbers section** (`backend/services/analyst_context/dataset_sections.py::_default_license`), so
`set license` has something to replace: a vocabulary id with its label, or "not set". A
custom `other:` default is text the user typed, so the line says only that the dataset has
a custom licence, whatever the privacy, and the text is never sent.

**Accept.** A `set` is stale (409) when the field no longer reads `target_text`; otherwise
`applied_before` records the value and the field is written, in the same commit as the
status. The health and stats caches key on `ds.updated_at`, which the write bumps. A
`dismiss` is stale when the finding is no longer active, which covers a dismissal written
by hand since. Otherwise it calls `notes_service.dismiss` with `actor="llm"`, the chat's id
and `commit=False`, taking the title and fingerprint from the report as the dismiss route
does, never permanent. `applied_item_id` is the new note, and `replaced_item_id` the live
dismissal it replaced, which only a resurfaced finding has. The cap's 422 leaves it pending.

**Undo.** A `set` is refused (409) unless the field still reads the proposed value, and
then `applied_before` goes back. A `dismiss` is refused unless its note is live and still
reads the reason; the note is removed, flushed, and the replaced one restored, since
`restore_item` refuses while a newer dismissal of the finding is live.

## The chat columns on the notes

`dataset_note_items.source_chat_id`, `app_note_items.source_chat_id` and
`note_item_history.chat_id` all point at `chats.id` with `ON DELETE SET NULL`: **deleting a
chat must never delete a note**, or its history. A chat's proposals cascade with its
messages. The migration adds the three columns through `batch_alter_table` rebuilds, since
SQLite cannot add a foreign key with `ALTER TABLE`; the history table's named CHECK
constraint survives the rebuild.

`target_item_id` has no foreign key on purpose: it names an item in either note table, and
an item gone since is exactly what `stale` reports.

## The page

`ProposalList` renders a reply's proposals under its text: the section, the old text struck
out for an edit or a removal, the new text, and Accept and Reject, or the outcome and Undo.
A `set` row shows the field's old value struck out and the new one, from the dataset query
`["dataset", id]`, the Health page's; it is out of date when that value no longer reads
`target_text`. A licence row adds `count_at_proposal`. A `dismiss` row names the finding by
its title, from the chat page's findings map; it is out of date once that finding is
dismissed and not resurfaced, and for a resurfaced one it shows the reason it replaces
struck out. The region is "Suggested notes" when every row is a note, and "Suggested
changes" otherwise. A `set` awaits the dataset's refetch before the chat's, and a `dismiss`
the report's: the other order showed an undone row as pending against the old value, out
of date for a moment.
A pending edit or removal whose note is no longer among the live notes
(`datasetNotesKey`, `APP_NOTES_KEY`), or reads differently from `target_text`, shows as out
of date with no buttons, as the server would refuse it. Each action invalidates the chat, the notes scope it touched, the health report
and the preview, since the notes are context. A `set` invalidates the dataset instead of
the notes, and a licence the whole provenance scope (`invalidateProvenanceScope`), since the
default is the effective licence of every image without its own.

**An accepted row offers Undo only when the server would take it** (`undoBlocked`), by
`undo`'s own rules:

- `set`: while the field reads `new_text`.
- `edit` and `dismiss`: while the applied note is live and reads `new_text`.
- `add`: unless the note is live and reads otherwise; a note removed by hand since needs no
  undoing.
- `remove`: always. The server refuses one only for a note deleted outright, which the live
  notes cannot tell from a soft-deleted one.

Otherwise the row keeps its outcome, drops the button and shows the server's own refusal
text, with `data-undoable="false"`; changed back, the button returns. Found in the live
check below, where the row offered an Undo that could only answer 409.

**The checks wait while the row's own action settles.** Both this one and the out-of-date
one are off while `act.isPending`, which holds until every refetch the action awaits is
back: read against half of them, an undone edit flashed "changed since" and an accepted one
lost its Undo for a moment, whatever order the refetches came back in.

**"Ask it to note this"** sits under the latest reply when it finished with no proposals. It
sends `ASK_FOR_NOTES`, a narrow follow-up asking for the block alone, for a model that
agreed to something but wrote no block.

## The live check (2026-12-11)

On a throwaway instance with Qwen 4 35B-A3B on Strata and the trials' synthetic Pip dataset
(target 1024, no default licence), driven in a browser:

- Asked to set the target resolution to 768 and the licence to CC-BY-4.0, the reply proposed
  both under "Suggested changes", each with the old value struck out, and also a dismissal
  nobody asked for. Accept wrote 768 and CC-BY-4.0, and the Health page's goal card read
  "target 768 px"; Undo put back 1024 and no licence, and both rows went back to pending.
- Asked to dismiss the short captions with a reason, it proposed `dismiss short_captions`.
  Accept moved the finding under "Dismissed (1)", with the reason as a dismissal note in the
  notes rail; Undo made it active again.
- The resolution accepted again, then set to 896 behind it (through the API, as a hand edit
  in the dataset dialog would): Undo answered 409, the toast read "That setting has been
  changed since; change it by hand instead.", and 896 stayed. The row still offered Undo,
  which led to the rule in § The page.

A finding chip whose finding has been resolved shows as plain text: with the licence set,
the reply's `[[finding:no_license]]` read as its raw token until the Undo brought the finding
back: a finding the report no longer holds is an unknown id, which stays as typed
([chat-ui.md](chat-ui.md) § Rendering a reply).

## Tests

- `backend/tests/test_note_proposals.py`: the parser (forgiving forms, the malformed corpus,
  numbers and words it must not split, other fences, a fence inside a line, an unclosed
  block, the count cap); three accepts at once applying the change once; proposals from a notes reply, accept,
  reject and undo with the history's actor and chat; numbers resolved through the manifest
  despite a reorder; hand edits never overwritten (accept goes stale, the undo of an edit or
  an add is refused); `stale`; the cap; `about_me`
  going to the app notes; a cut-off reply proposing nothing; and deleting the chat keeping
  its notes with the links nulled.
- `backend/tests/test_setting_proposals.py`: the `set` and `dismiss` parser, forgiving and
  strict (the fake's `settings-malformed` corpus); the `settings` reply's four proposals
  accepted and undone, the dismissal's actor and chat; lines dropped for what the context
  did not show, for a value already held, and a second line for one field or finding; the
  baseline taken from the context, so a hand edit during the reply goes stale; the prompt
  offering each line only with its category; a setting changed by hand
  never overwritten; a dismissal stale once the finding is dismissed by hand; a resurfaced
  finding dismissed again and undo restoring the old reason; and the licence line, which
  never carries a custom licence's text.
- `frontend/e2e/chat-notes.spec.ts`: "Ask it to note this", then the notes reply's two
  suggestions accepted, undone, rejected and accepted again, the accepted note then edited
  by hand, which takes its Undo away, ending on the Health page; and the `settings` reply's
  target resolution accepted, undone and accepted again, its Undo gone while the field is
  set by hand and back once it is set back, ending on the Health page's goal card.
