# Image and filter numbers

**Status: living.** M12 follow-up batch B; rulings in decision 21's batch B amendment.
How a chat numbers the images and filters its tools show, so a model names either by a
number the server resolves, never by a path, an id or a filter of its own: the rule that
note numbers ([proposals.md](proposals.md) § Numbers mean what the reply was shown) and
finding ids already follow. The tools that hand numbers out are
[tool-registry.md](tool-registry.md); the chips a reply draws from them are
[chat-ui.md](chat-ui.md) § Rendering a reply.

## Where things live

- `backend/models/chat.py::ChatRef`, table `chat_refs` (migration `a3c9e5f1b7d2`),
  `ChatMessage.attached_filter` (migration `e9a3c5f1b8d2`), and `ChatImageSet` /
  `ChatImageSetMember` (`chat_image_sets` / `chat_image_set_members`, migration
  `d8f2a6c4e1b9`, Decision 25 Step 6; `chat_id` made nullable in migration `a7c9e2b4d6f8`
  for standalone `kind="quota_set"` sets built on the Health → Attributes tab, which survive
  chat deletion and cascade on dataset delete; downgrade drops `chat_id IS NULL` sets and
  members first).
- `backend/services/image_set_service.py`: `create_set`, `get_set`, `get_sets`,
  `get_sets_recursive`, `set_filter`, `rank_subquery`, `spec_query_privacy_categories`,
  `collect_recipe_specs`, `describe_set`, and `describe_set_brief`.
- `backend/services/analyst_refs.py`: `canonicalize_filter`, `number_images`,
  `number_filter`, `peek_filter`, `resolve_image`, `resolve_filter`, `resolve_images`,
  `issued_image_numbers`, `number_of`, `describe_filter`, `describe_filter_for_db`,
  `describe_filter_for_model`, `describe_filter_for_privacy`, `attached_filter_categories`,
  `missing_filter_target`, `check_attachable_filter`, and `chat_refs`.
- `ChatDetail.refs` on `GET /chats/{id}`, `GET /datasets/{dataset_id}/image-sets/{set_id}`,
  and `POST /datasets/{dataset_id}/image-sets/{set_id}/save-as-label`
  (`backend/routers/chats.py`), read by `frontend/src/components/chat/chatRefIndex.ts` (the
  index), `chatRefs.tsx` (the chat chips), `frontend/src/components/gallery/SetScopePill.tsx`
  (the gallery set pill and **Export this Set**), `frontend/src/components/gallery/GalleryActiveChips.tsx`
  (non-set filter chips), and `frontend/src/hooks/useGalleryQueries.ts`
  (the set query and **Save as Label**).

## Per chat, not per reply

A note number is resolved against the reply that showed it, because notes are renumbered
as they change. An image number cannot work that way: **history carries a reply's text but
never its tool results** ([tool-loop.md](tool-loop.md) § What is stored, and what history
sends), so "image 12" from two turns back must still mean the same image when the model
cites it again, or when D's label action and F's `view_images` name it. So:

- **Each kind counts from 1 per chat.** A tool numbers an image the first time it shows
  it, and the same image keeps its number for the rest of the chat. `key` is the image id,
  or for a filter its spec as canonical JSON (`filter_key`), so a filter written in another
  order gets the same number.
- **Only a number the chat gave out resolves.** A made-up number is an error for the
  model ("This chat has no image 40"). Numbers run in order, and one can be given to an
  image whose line the result then cut for size, so a guess at the next number may land;
  that is harmless, since `get_image` still reads each detail through the chat's privacy.
- **A number is checked against the chat's dataset** each time it resolves: an image moved
  to another dataset reads as gone, as a deleted one does.
- **There is no foreign key to the image**, for the reason the labels mirror has none
  (`docs/dev/labels/consumers.md`): a snapshot restore re-inserts a deleted image under its
  old id, and the number then works again. The chat cascades.

## Written by tools, committed by the loop

`number_images` and `number_filter` flush, never commit. `chat_runner._run_tools` commits
**after each call**, not with the round's `ChatToolCall` rows: a flush takes SQLite's write
lock, and holding it through a slower call later in the round (`compare_snapshot` diffs a
snapshot against live state or another snapshot) would keep every job's write waiting on it
(the review of 2026-12-11 caught this). A commit that fails, for a chat deleted mid-turn or a handler that broke the
session, is rolled back and loses only that call's numbers; the dataset row is read again,
since a rollback expires it. This is the one thing a tool writes; everything else is a read.

Where numbers come from:

- `sample_captions` and `compare_snapshot`'s added images number what they show.
  `compare_snapshot` numbers only while file names are shared, since otherwise every line
  is withheld and the number would reach nobody; its removed images have no row to name.
- `get_image` numbers an image it was asked for by file name. A duplicate's root is named
  by its number only if it already has one (`number_of`), so reading one image never
  numbers another.
- An attachment is numbered when its message is sent (`chat_runner._start`), and
  `view_images` numbers what it shows ([images-chat.md](images-chat.md) § Attachments,
  § view_images).
- `list_images` peeks ref numbers via `peek_numbers` to measure exact rendered widths
  against the tool-result character cap, then calls `number_images` only for the shown
  prefix ([tool-catalog.md](tool-catalog.md) § `ToolFilter` and sampling).
- `breakdown(by="video_frames")` (Decision 25 Step 13) numbers each shown extracted video
  (`{"source_video_id": video.id}`) via `number_filter` while `file_names` is shared (skipping
  unextracted 0-frame videos and minting no refs when `file_names` is off) so the model can
  cite a video's frames in its reply, pass `filter_number=N` to `count_images`,
  `sample_captions`, `view_images`, `list_images`, or `find_near_duplicates`, pass `N` in
  `make_set`'s `all_of` or `any_of`, or write `filter:N` in an action
  ([tool-catalog.md](tool-catalog.md) § Breakdown views and `summary_line`).
- `breakdown(by="content")` numbers each shown content group (`{"content_group": id}`) via
  `number_filter` so the model can cite `[[filter:N]]`, pass `filter_number=N` to
  `sample_captions`, `view_images`, `list_images`, or an action, or combine it with other
  filters via `ToolFilter.content_group_filter` ([tool-catalog.md](tool-catalog.md) § `ToolFilter` and
  sampling, [content-groups.md](content-groups.md)).
- `search_visual` numbers its top and borderline hits via `number_images` so the model can
  cite `[[image:N]]`, inspect them with `view_images`, or attach them as `examples:` in
  `update_content_groups`, and (Decision 25 Step 6) saves its full match as a fixed
  `ChatImageSet` numbered via `number_filter` (`{"image_set": id}`) so the reply can link
  all matches in the gallery, narrow them with `count_images`, or act on them
  ([tool-sets.md](tool-sets.md) § Visual search (`search_visual`)).
- `find_near_duplicates` (Decision 25 Step 7) stores all grouped members in one fixed
  `ChatImageSet` (`kind="near_duplicates"`, `part="keep"|"extra"`) and numbers two filters
  via `number_filter`: extras (`{"image_set": id, "image_set_part": "extra"}`) and all
  members (`{"image_set": id}`), plus up to 5 sample groups via `number_images`
  ([tool-sets.md](tool-sets.md) § Near-duplicate search (`find_near_duplicates`)).
- `make_set` (Decision 25 Step 8) returns a live filter via `number_filter` when a pure
  `all_of` fits in one `FilterSpec`, or saves a fixed `ChatImageSet` (`kind="make_set"`)
  holding structured `all_of_specs` / `any_of_specs` / `none_of_specs` plus ranking and
  slicing options rendered by `image_set_service.describe_set`
  ([tool-sets.md](tool-sets.md) § Combining filters and building sets (`make_set`)).
- `solve_quota` (M13 Phase 3) saves a fixed `ChatImageSet` (`kind="quota_set"`,
  `part="keep"|"runner_up"`) and numbers up to two filters via `number_filter`: selected
  keeps (`{"image_set": id, "image_set_part": "keep"}`) and, when non-empty, runner-ups
  (`{"image_set": id, "image_set_part": "runner_up"}`)
  ([tool-sets.md](tool-sets.md) § Quota solver (`solve_quota`)).
- A look-for run's line in the context numbers both its yeses (`{"look_for_run": id}`) and
  its noes (`{"look_for_run": id, "look_for_answer": "no"}`) via `number_filter` in
  `analyst_context` ([look-for.md](look-for.md)), and `breakdown(by="look_for")` numbers
  both the same way. The preview only looks: it calls `peek_numbers` and `peek_filter`,
  which hand out nothing.
- An attached gallery filter (`PreviewRequest.filter_spec` / `SendRequest.filter_spec`) is
  validated via `check_attachable_filter`, peeked on preview (coordinating `ahead` with
  `_look_for_lines` so numbers never collide), and numbered and stored on
  `ChatMessage.attached_filter` on send (`chat_runner._begin`). Its description goes in
  the user message like typed text, with `filter_privacy_warnings` flagging any disabled
  privacy categories on the composer chip and in `ContextDialog`.

## The filter's words

`describe_filter(spec)` writes Crucible's words for all 48 `FilterSpec` fields: "captioned
· short side under 768 px". The tool result shows them, and so does the chip, so **a chip
always says what it opens**; the model never labels a link. The one exception is a
`search`, whose text is the model's, shown in quotes, so the tool sends the description as
a cleaned `numbers` item rather than an `own` one. The words follow the filter builder:
`score_is_null` counts only when true, and then score bounds (`min_score`, `max_score`,
`max_score_lt`) are ignored, so `ToolFilter` refuses `false` and the combination rather
than let a chip describe images it does not open. A key the function does not know is shown
as itself, never dropped. Given `label_names` (plus `run_phrases`, `video_names`, and
`content_groups` from `chat_refs`), the words name the subfolder, labels (with `and`/`or`
from `label_match`), detection class, custom licenses, source video, and content group for
the chip the user reads; without them, as in `count_images`'s result, those names are
redacted ("in the subfolder given", "a custom license"), since that line goes out as
numbers. `FilterRefOut.replaced` marks a `content_group` whose grouping was replaced by a
later regroup so `FilterRefChip` renders muted instead of opening an unfiltered gallery.

For fixed image sets (`image_set`, Decision 25 Step 6), `FilterRefOut.is_set` marks the
ref as a fixed set and `FilterRefOut.gone` marks one whose `ChatImageSet` row has been
deleted. `frontend/src/hooks/useGalleryQueries.ts` also queries `GET /datasets/{dataset_id}/image-sets/{set_id}`
so a gallery set chip always renders Crucible's recipe (marking it as a fixed set) and
turns into a warning chip naming it as gone when its chat is deleted.
`describe_filter_for_model` renders privacy-redacted set recipes for tool results
(redacting nested folder/label/video/group/custom-license names, redacting another
chat's visual-search phrases when `identity` is off, and redacting `quota_set` axis/value
keys unconditionally whenever `identity` is off — even for the chat that created the set —
since dataset attribute names are `identity` data), while `describe_filter_for_db` renders full names
for user chips and action cards. Example image numbers in a set's recipe are shown only
when the reading chat owns that set (`chat_id`); another chat or the gallery chip says
"like 1 example image" instead, decided per set for nested recipes. Nested `image_set`
recipes stop expanding at `MAX_SET_DESCRIBE_DEPTH = 2` (falling back to
`image_set_service.describe_set_brief`, `"a fixed set of N images"`), top-level
descriptions cap at `MAX_FILTER_LABEL_CHARS = 500` characters, and both
`describe_filter_for_privacy` (single preloaded name lookup + memoized recursion) and
`attached_filter_categories` (shared `visited` set over `get_sets_recursive`) traverse
repeated set DAGs in linear time rather than exponentially.

## For an action

Batch D2's filter and image scopes ([actions.md](actions.md) § Scopes) resolve through
`resolve_filter`, a filter number to the spec the chat stored, and `resolve_images`, image
numbers to the ids still in the dataset, in the order given and once each.
`update_content_groups` also resolves `examples: images:...` patch tokens through
`resolve_images` ([content-group-actions.md](content-group-actions.md)). Both answer
only for numbers this chat gave out, and a number gone since drops out, so an action can
name images the model met in a tool result and still write no id.

## For the page

`chat_refs` returns every number the chat gave out: an image's id and file name (both None
once it has left the dataset), a filter's spec and words. The page fetches them with the
chat (`GET /chats/{id}`) and again on each `tool_result` event, so a number is known before
the reply text that cites it arrives. The chips are in [chat-ui.md](chat-ui.md).

**Reply-scoped ceilings and invalid references (Decision 25 Step 3).** At `_finish`,
`_finish_failed` (including its final `error` SSE event), and `mark_interrupted` (the startup
sweep over flushed `partial` rows), `chat_runner._record_ref_state` records the highest
committed `ChatRef.n` per kind on `ChatMessage.refs_ceiling` (`{"image": int, "filter": int}`)
and scans prose outside suggestion blocks for any `[[image:N]]` / `[[filter:N]]` not issued
yet or any `[[doc:...]]` (case-insensitive, optional `.md`) that does not resolve against
`user_docs_service.get_index()` (fetched once per reply), storing up to `MAX_INVALID_REFS`
(20) on `ChatMessage.invalid_refs`. `ChatMarkdown` only links numbers within `refs_ceiling`
(so an invented `[[filter:8]]` never binds retroactively once a later turn issues filter 8),
`MessageList` shows separate compact notices under the reply (`chat-invalid-refs`) for
unissued numbers vs. unknown guide links, and `_history` names each separately in
`[Crucible note: ...]` on the next turn (instructing the model to use only issued numbers or
to call `search_docs`/`read_doc` for guide links). Only legacy pre-Step-3 rows keep
`refs_ceiling = NULL` (unbounded).

## The live check (2026-12-11)

On a throwaway instance with Gemini 2.5 Flash and six synthetic images, a reply counted
the uncaptioned images and cited `[[filter:1]]`, sampled their captions and cited
`[[image:1]]` and `[[image:2]]`. The filter chip ("2 images · uncaptioned · Open in
gallery") opened the gallery in a pane beside the chat on exactly those two, through the
gallery's own caption control; the image chip opened the first one's detail view beside
it. With File names and Prompts turned off for the chat, `get_image` on image 1 sent no
file name and said "Not shared in this chat: 1 file names" for its subfolder, and the
reply's manifest no longer listed file names. Prompts withheld is covered by the tests
only: image 1 carried none.

## Tests

`backend/tests/test_analyst_refs.py`: numbering per chat and per kind, the same number on a
repeat, a filter in another key order, an image moved away and one deleted and restored
under its old id, the cascade, the tools numbering what they show, the `refs` on
`GET /chats/{id}`, and `describe_filter`'s words. `test_chat_tools.py`'s
`test_a_rounds_numbers_are_stored_for_the_page` runs a round through the loop and reads the
numbers back. `backend/tests/test_analyst_memory_feedback.py` tests `refs_ceiling` and
`invalid_refs` across `_finish`, `_finish_failed`, and `mark_interrupted`.
`backend/tests/test_image_sets.py` tests fixed image-set storage, cascades, query plans,
privacy-category enforcement (`_stored_refusal` and 256-combo matrix), recipe redaction,
gone-set handling, and `search_visual` + `add_label` end to end; `backend/tests/test_near_duplicates.py`
covers `find_near_duplicates` fixed sets (`extra` and all members), chaining drift, and
transitive privacy; `backend/tests/test_make_set.py` covers `make_set` live-filter vs.
fixed-set refs, look-for `"not"` exclusions, ranking, per-group caps, and structured recipe
descriptions; their Playwright journeys live in
`frontend/e2e/chat-image-sets.spec.ts`. The e2e journey for basic refs is
the second test in `frontend/e2e/chat-tools.spec.ts`.
