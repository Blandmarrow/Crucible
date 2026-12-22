# Caption edits

**Status: living.** The analyst's caption-edit actions (M12 follow-up batch E): what each
one changes, how it counts, the card's examples, the shared Undo by caption hash, and the
Bulk Edit page's "Whole words only", which shares their text edit. The machinery they run
on (the block, parser and scopes) is [actions.md](actions.md), and inline execution and
`chat_action_changes` live in [action-lifecycle.md](action-lifecycle.md);
the card is [action-card.md](action-card.md). The rulings are
[decision 21](../decisions/21-dataset-analyst-followup-actions.md)'s batch E amendment,
building on rulings 7 and 8 of 2026-12-10. The family hub is [../analyst.md](../analyst.md).

E1 built `replace_text` and everything the edits share; E2 added `add_trigger_word`,
`remove_trigger_word` and `merge_tags` on the same pieces.

## Where things live

- `backend/services/analyst_caption_edits.py`: each edit's count, ids, detail, work and
  title, built from one text transform per action (`counter`, `ids_of`, `detailer`,
  `executor`), and `caption_undo`. Registered in `analyst_actions.ACTIONS`;
  `analyst_actions` imports it, so it imports from `analyst_actions` only inside
  functions.
- `backend/services/caption_service.py`: the text edits (`replace_words`, `tidy_caption`,
  `add_trigger`, `remove_trigger`, `merge_tag` and `remap_tags`, the whole-tag rewrite the
  Consolidate Tags apply shares) and `apply_caption_edits`, the one writer of a bulk caption change, which
  `bulk_edit_captions` (the Bulk Edit route) uses too.
- `backend/tests/test_chat_caption_edits.py`; the Bulk Edit route's whole-word test is in
  `backend/tests/test_caption_bulk_http.py`; the e2e journey is
  `frontend/e2e/chat-caption-edit.spec.ts`, against the fake LLM's `caption-edit` reply.

## The text edit

**Literal, whole-word, case-sensitive** (ruling 3). The model never sends a pattern:
`replace_words` escapes the text and adds a word boundary only at an edge that is a word
character, so "cat" never matches inside "category" and "(red)" still matches after a
space. The replacement is passed as a callable, so nothing in it is read as a template.
Stdlib `re` is safe here because the pattern is an escaped literal (CLAUDE.md § Key
invariants, on client-supplied regex).

**A changed line is tidied** (`tidy_caption`): runs of whitespace collapse, and commas with
nothing between them go, with any at either end or just before closing punctuation. A comma
inside a number ("1,000") stays. Only a line that held a match is tidied, so a multi-line
caption keeps its other lines and its line breaks: tidying the whole caption flattened them,
which the Opus review of E1 caught. A caption with no match comes back byte for byte, so it
never counts as a change. The Bulk Edit page's "Whole words only" runs the same function, so the two cannot
disagree; without the box its literal path still matches inside words, as before.

## Counting and the card

**An edit counts only the captions it would change**, from the scope's ids in the gallery's
order (`_changes`). That count is the card's, its ids are the ones `scope_key` pins, and an
image whose caption would not change is never written. A scope with nothing to change is
out of date like an empty filter.

**The detail carries up to three examples** (ruling 9), the first changes in that order,
each cut to a 400-character window that starts a little before the change. They are part of
the pinned `detail`, so a caption edited between the card and Confirm makes Confirm a 409,
even where the same images would still change: the user confirms what the card showed.
They go to the card only; no model sees them.

**The changes are worked out once per request** (`_changes`): a preview asks for the count,
the detail, the ids and the thumbnails, and confirm for most of them again, all on one
resolved `Scope`, which keeps the result in `Scope.cache`. Each action may name a
**needle**, text a caption must contain to change (`replace_text`'s text to find), and SQL
skips the rest with `instr`, which is case-sensitive as the edit is (a `LIKE` is not). The
text work runs on the default pool, off the event loop, since an edit with no needle reads
every caption in scope. A pending card previews again whenever any job ends, so without
these an `all` card on a large dataset froze the server for seconds per card (the Opus
review of E1).

## `replace_text`

`replace_text "old" "new" <scope>`, any finding, a filter, images or `all`, while the chat's
Captions category is on (ruling 7: its count could spell out caption text one guess at a
time, as `search`'s could). `clean_replace` strips both, refuses a blank first or the same
text twice, and accepts `""` as the second, which deletes (ruling 2); a line with no second
argument is dropped. The title says "Replace … with …" or "Delete … from …". Two lines that
differ only in case are two cards (`fold_args=False`), since caption text is case-sensitive.

## Trigger words

`add_trigger_word "w" <scope>` and `remove_trigger_word "w" <scope>`, any finding, a filter,
images or `all`, while Captions is on. `clean_word` strips the word and refuses a blank one
or one with a comma, which would split it into two tags. "Tag-style" is the health report's
own test, `is_tag_like` (imported inside `caption_service`'s functions, since
`similar_captions_service` imports `dataset_service`, which imports `caption_service`), on a
one-line caption: a multi-line caption takes the prose path, which keeps its lines, since
splitting on commas alone glued tags across a line break (`_tag_style`, the Opus review of
E2). Case matters in all three edits.

- **Adding puts the word first** (ruling 5): a caption that has it as a comma-separated part
  further back, tag-style or prose ("a woman in a park, zxc"), has it moved to the front, not
  doubled; one where it is first already is unchanged, and so is a prose caption that starts
  with it. **An uncaptioned image is skipped**: a caption of the word alone would take it out
  of the `uncaptioned` finding, and `caption_uncaptioned` would then pass it by. The card's
  note counts those as the Health page does (`caption_text` is `""`); a caption of spaces
  alone is skipped too, uncounted. Adding names no needle, so it reads every caption in scope.
- **Removing drops the word wherever it stands**: a whole tag from a tag-style caption
  (`zxc style` is another tag and stays), a whole word from prose through `replace_words`,
  so the commas are tidied. Its needle is the word. A caption that was the word alone ends
  empty, so its image becomes uncaptioned and its sidecar goes; Undo puts it back.

## `merge_tags`

`merge_tags "old" "new" <scope>`, while Tags is on (ruling 7). `clean_merge` wants two tags,
neither blank nor holding a comma, and not the same tag. **Tag-style captions only**
(ruling 4): each caption holding `old` as a whole tag gets `new` instead, and one that held
both keeps one, through `remap_tags`, the rewrite the Consolidate Tags apply uses, which also
keeps any other repeated tag once and rejoins with ", " (the card's note says so)
(`docs/dev/tag-consolidation.md`). A prose caption is left alone, and the card's note counts
those that mention `old` as a whole word. Its needle is `old`.

## Running and Undo

**At Confirm, inline** (ruling 8 of the amendment): no job and no snapshot, through
`apply_caption_edits` on the pinned ids. Each change is a `chat_action_changes` row,
`kind="caption"`, with the caption before and `after_hash`, the `caption_hash` of the text
written. The sidecars come back in `Outcome.sidecars`; `_run_inline` writes them after every
row is staged and flushed, just before its commit ([action-lifecycle.md](action-lifecycle.md) § Inline execution and Undo),
and refreshes the dataset's stats after the commit, as the Bulk Edit route does. A write or
commit that fails partway rolls the rows back and rewrites every file with what it held
before (`Outcome.sidecars_before`, best effort), so no file is left ahead of its row for a
rescan to read back in.

**Undo by hash** (ruling 8 of 2026-12-10, `caption_undo`): the old text goes back only where
the caption's hash is still the one the action wrote. A caption edited since, by the user or
any job, is left as it is; an image gone from the chat's dataset is counted as gone; the
summary says how many of each ("Put back 1 caption; 1 was edited since and left as it
is."). The hash answers "is this still the analyst's caption", which `captioned_by` cannot,
since not every edit path sets it. A caption-check answer the edit made stale is current
again once the old text is back, since the check reads staleness by the same hash. **Undo
restores the text only**: `captioned_at` reads the time of the undo, and an AI-artifact flag
that an emptying edit cleared stays cleared, since the flag described text the edit
removed.

The card refreshes the caption views itself after Confirm and Undo, through
`invalidateCaptionScope` ([action-card.md](action-card.md)), since no job's end does it.

## The live check

E3, 2026-12-12, on a throwaway instance (port 8210, its own database and datasets folder)
with Qwen 4 Q8 through the rig's Strata, never probed, so offered no tools: three captioned
images ("pip, red fox, sitting, forest, blond hair", "pip, red fox, running, meadow", and a
prose caption about a fox in a forest), one chat per edit. Each reply proposed one card
with the `all` scope: replace "forest" with "woodland" (2 captions), add "pipfox" (3) and
merge "blond hair" into "blonde hair" (1, the prose caption left alone). Each preview
showed the right examples; Confirm wrote captions and sidecars that matched; Undo put every
caption and sidecar back. The trials are [trial-runs-m12.md](trial-runs-m12.md) § Batch E,
four runs each.
