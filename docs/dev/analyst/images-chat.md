# Images in chat turns: attachments and `view_images`

**Status: living.** M12 follow-up batches F2–F4; rulings in decision 21's batch F amendment
(`docs/dev/decisions/21-dataset-analyst-followups.md`). How chat turns carry dataset images:
user attachments (F2), dragging gallery cards onto a chat pane (F4), and `view_images`
(F3) letting the model ask to see images itself. The shared gates, per-model vision check
(including `image_tokens` measurement), and JPEG payload live in [images.md](images.md);
the tool loop lives in [tool-loop.md](tool-loop.md); the family hub is
[../analyst.md](../analyst.md).

## Where things live

- Attachments: `ChatMessage.attachments` (migration `c2e8a4f6d1b3`), `image_ids` on
  `SendRequest` and `PreviewRequest`, `TextPart`/`ImagePart` in `backend/schemas/chat.py`,
  `backend/services/analyst_context/history.py::_attachments`, `analyst_images.check_attachable`, `materialize`,
  `image_tokens_for`, `image_tokens_for_size`, and `request_chars`, `analyst_refs.peek_numbers`; on the page,
  `chatStore.attached`, the composer's chips, `MessageList`'s thumbnails and the
  **Ask the analyst** entry points.
- `view_images` (F3): `analyst_tools._view_images` and `_sample_page`, `ImageItem` and
  `ToolRender.images` in `backend/services/analyst_context/contracts.py`, `VIEW_PER_CALL`, `VIEW_PER_REPLY`, and
  `VIEW_RESERVE_MAX_IMAGES` in `analyst_images.py`, `chat_runner._run_tools`, `_execute`,
  `images_fitting_window`, `effective_tool_turn_chars`, and `_effective_prompt_tokens`,
  `ChatToolCall.images` (migration `d4f1a7c3e9b2`); on the page, `ToolCalls.tsx`'s
  thumbnails.
- The drop (F4): `frontend/src/components/chat/chatDrop.ts`, `chatStore.dropHover`, and
  the chat branch of `frontend/src/hooks/useGalleryDnd.ts`
  ([../gallery/drag-gestures.md](../gallery/drag-gestures.md) § Dropping cards onto the
  analyst chat).

## Attachments

F2; rulings 3, 4, 5, 8, 10 and 11. The user attaches up to `MAX_ATTACHED_IMAGES` (8) images
of the chat's dataset to a message; the model sees their pixels with that message only.

- **Stored as numbers.** The send checks every id is an image of the chat's dataset
  (`check_attachable`, 422 otherwise, and past 8), numbers them with
  `analyst_refs.number_images` and stores the numbers on the user row in the same commit,
  so the reply's build finds them. Numbers, not ids, with no foreign key, as `chat_refs`
  (ruling 4): a model cites `[[image:N]]` and the label actions can name them.
- **Pending, and sent once.** `backend/services/analyst_context/history.py::_attachments` calls the images on user
  messages after the newest reply the model wrote **pending**: a failed reply leaves them
  pending, so the next send shows them again. Only pending images go, at most 8 in one
  send, and only past `image_gate`. Every message with attachments carries a line of
  Crucible's words under its text, saying what is true of each image: "Attached:
  [[image:3]], [[image:4]] (shown below).", "(not shown to you: <reason>)" when a gate is
  shut (ruling 3: the number still works), "(not shown: past the limit of 8 images in one
  message)" when failed replies left more than 8 pending, or "(no longer in the
  dataset)". An earlier message's line reads the reply that answered it: "Attached
  earlier: [[image:3]] (shown with that message, not sent again)" only for a number in
  that reply's `images_sent`, else "(never shown to you)", so a model is never told it saw
  an image that was held back or could not be read (the F2 review).
- **Parts, then pixels.** The images that go ride on the newest user message: its text,
  then per image a text part `[[image:N]]` and an `ImagePart` naming the number and id.
  `ContextMessage.content` is a string or such a list, and `.text()` reads its text.
  `build_context` decides what goes; `chat_runner._start` turns each image part into its
  pixels with `analyst_images.materialize`, after the build and **before the reply row**,
  so the preview and the stored manifest never carry base64, no await sits between
  registering the run and starting its task, and the manifest's `images_sent` drops the
  numbers that could not be read. A missing row, an out-of-tree path or a file that raises
  becomes "(image N could not be read)", and the turn goes on; nothing but a cancellation
  leaves `materialize`.
- **Counting.** The manifest records `images_sent` and `categories["images"]` (items, no
  chars). `estimated_tokens` and `size_budgets` count each attached image via
  `analyst_images.image_tokens_for_size(provider, model, width, height)` (using the Check
  vision measurement when `max_image_px` still matches — scaled down by sent pixel area
  with a `1,000`-token floor when measured above `1,000` — or `fallback_image_tokens` at
  the sent long side when unmeasured; see [images.md](images.md) § The payload). Every
  request-size estimate goes through
  `chat_runner._request_chars(..., image_tokens=cfg.image_tokens)`, which delegates to
  `analyst_images.request_chars` and counts each image as `image_tokens * 4` characters,
  never its base64, which would read as tens of thousands of tokens to the budget check
  between rounds.
- **The preview.** `PreviewRequest.image_ids` shows a draft's images before the send, under
  the numbers a send would give (`peek_numbers`, which writes nothing), even before any
  text is typed. "What gets sent" draws an image part as its thumbnail. An attached id no
  longer in the dataset (deleted or moved since) is a 422 on the send, but the preview
  leaves it out and names it in `dropped_images`, and the page takes it out of the draft
  with a notice, rather than every send failing on it.
- **The page.** `chatStore.attached` holds the images waiting for a dataset's next
  message (not one chat's), deduped and capped at 8, not persisted; an accepted send takes
  out the images it carried, and only those. **Ask the analyst**, on the gallery's selection
  bar (`ask-analyst`, shown by default, so `hydrateSelectionBar` appends it to a saved bar
  too) and on the image detail page, adds to it and opens the chat beside through
  `useOpenChatBeside`, which focuses a chat pane already on that dataset. The bar's button
  is disabled past 8, across datasets, or when none of the selection is in this pane's
  dataset. **Dragging gallery cards onto a chat pane beside** (F4) adds to it too, with the
  drag's selection rule; a chat on another dataset refuses the drop (ruling 5). It needs no
  shared drag context: the chat pane marks itself as a zone and the gallery's drag
  hit-tests the pointer ([../gallery/drag-gestures.md](../gallery/drag-gestures.md) § Dropping
  cards onto the analyst chat). The composer shows the chips, "N / 8" and, when the gate is
  shut, "Sent as numbers only"; a sent message shows its attachments as image chips.

## view_images

F3; rulings 6, 7, 8, 11 and 12, and two choices the user made with the F3 plan on
2026-12-12. The model asks to see images; the tool's own rules, as a row among the others,
are in [tool-catalog.md](tool-catalog.md).

- **Offered only past every gate.** `build_context` reads `image_gate` once; the tool is a
  `vision` tool, which `analyst_tools.offered(privacy, vision)` keeps only when the gate is
  open, on top of its `needs` (Numbers and Images) and the tool-call probe. The gate's
  answer travels as `ContextBuild.images_ok` to the loop, so a reply's tools run under the
  gate of its send, as they run under its privacy. With the tool offered, an earlier
  attachment's line ends "Call view_images to look again." (ruling 10), and the system
  prompt gains `VIEW_PROMPT`; a model never offered the tool is never told of it (the F3
  review). Called anyway, it is refused with "images cannot be sent to this model now"
  rather than a privacy reason that is not true.
- **What it shows.** Image numbers (up to `max_images_per_reply`), a filter's number from
  `count_images`, a finding's id, or none of them for the whole dataset (the user's choice,
  as `sample_captions` does). A filter, a finding, or the whole dataset gives a page
  through `_sample_page`, the helper `sample_captions` shares: pass optional `sort_by`
  (any gallery sort field plus `video_order`) and `sort_order` to inspect in deterministic
  sorted order (sorting by `filename` requires `file_names`, and `sort_by` is refused with
  an explicit `images` list; Decision 25 Step 14), or omit `sort_by` for a fixed stratified
  sample (or rank order on content groups/sets) where the same call shows the same images
  and a later page at the same limit shows others. **A stored filter is checked
  again** (`_stored_refusal`, `_filter_refusal`'s rules on the stored spec): the privacy may
  have narrowed since `count_images` numbered it, and re-running a caption search, a
  subfolder or a label filter would send a match count and images chosen by text the chat
  no longer shares (the F3 review reproduced it).
- **Pixels through the filter.** The handler returns an `ImageItem` per image beside a
  text line naming its number. `render_tool_result` lets an `ImageItem` through only while
  Images is on and `images_ok`, as it lets a text item through only while its category is
  on; otherwise it is withheld and counted. The ones that pass come back in
  `ToolRender.images`, never in the text, and add `images` to the result's categories.
- **Made into pixels in `_run_tools`**, before the call's row is stored, with F2's parts
  and `materialize` at the provider's `max_image_px` (now on the `_Provider` snapshot).
  The row's `images` and the manifest's `categories["images"]` (items counted by the
  image) record only images that encoded; one that cannot be read is a line saying so and
  costs nothing.
- **Sent in a user message after the results** (ruling 7): after the round's `tool`
  messages, one user message holds an intro line chosen by which vision tool(s) ran in the
  round (`execution.py`: `"The images from view_images, as its result said:"`, `"The
  training sample images from view_training_samples, as its result said:"`, or `"The images
  from the tool results above, as their results said:"` when both ran) followed by each
  image after its `[[image:N]]` or sample/sheet caption. It stays in the request for the reply's later
  rounds (the user's choice: the model keeps sight of them while it works), and
  `_request_chars` counts each at `cfg.image_tokens * 4`, so the budget check between rounds
  sees them. **Room is kept for them**: with the tool offered, sizing reserves
  `min(max_images_per_reply, VIEW_RESERVE_MAX_IMAGES)` (at most 8) images' worth at
  `min(per_image_chars, IMAGE_CHARS)` (`<= 1,000` tokens each) before it sizes history and
  tool text, so a small window does not overflow right after the model looks (the F3
  review), efficient vision models (~260–300 tokens/image) keep more history room, and high
  `max_image_px` or user-configured image limits never starve chat history (Decision 25
  Step 4). History never carries tool results, so they leave with the reply (ruling 10).
- **The caps.** One call may ask for up to `max_images_per_reply` (sized per send in
  `analyst_tools.tool_specs(..., max_images=...)` without mutating `TOOLS`, and validated by
  `ViewImagesArgs` / `ViewTrainingSamplesArgs` via Pydantic validation context; omitting
  `limit` defaults to `min(VIEW_PER_CALL, max_images_per_reply)`). `view_training_samples`
  shares the reply's `sizing.max_images_per_reply` allowance (and window-fitting checks)
  with `view_images`, counting each encoded standalone image or `2×2` contact sheet as one
  slot. `_execute` counts the images a reply was sent
  and passes the rest of `sizing.max_images_per_reply` into `_run_tools`, where each call
  checks `images_fitting_window` (using `cfg.image_tokens`) against the prompt grown by
  earlier calls in the same round (`ToolCtx.images_left`, [tool-loop.md](tool-loop.md)
  § One turn, several calls). That check reserves `min(max_tokens, 4_000)`
  (`IMAGE_WINDOW_OUTPUT_RESERVE_MAX`) inside 85% of the window, so a high Max tokens set for
  reasoning models does not starve image room on 32k contexts. A sample page larger than
  what is left shows its first images and says so; a call with none left is an error asking
  the model to answer from what it saw (and naming context size, Max tokens, or starting a
  new chat when the window capped it). Both name the window instead when that is what
  lowered the number (`ToolCtx.images_window_capped`).
- **Tool-text trimming and real `tokens_in` safety net.** On a **known** context window,
  once viewed images pass the upfront image reserve (`viewed * image_tokens >
  VIEW_RESERVE_MAX_IMAGES * min(image_tokens, IMAGE_TOKENS)` — identical to `viewed > 8`
  for models at `<= 1,000` tokens/image) — or whenever a completed round's real server
  `tokens_in` exceeded our character estimate (`_effective_prompt_tokens`, upward-only) —
  `effective_tool_turn_chars` also holds remaining tool-result text to what 85% of the
  window leaves (updating after each call in a round alongside image room), while keeping
  the `TOOL_TURN_MIN_CHARS` (`6,000`) floor when only the server's count triggered the cut
  and the prompt, remaining floor, and output reserve still fit the whole window. When the
  window is unknown, `effective_tool_turn_chars` leaves `sizing.tool_turn_chars` unchanged,
  while billed `_budget_stop` still uses `_effective_prompt_tokens` either way.
- **The page** shows the images as thumbnail chips in the call's details
  ([chat-ui.md](chat-ui.md) § Tool calls), from `ToolCallOut.images`.

## The live check (2026-12-12)

F2's live check, on a throwaway instance with Gemini 2.5 Flash: two drawn images attached
to one message (a red circle and a blue triangle, 600×500) were described correctly, each by
its number, with `images_sent` [1, 2]. A paced follow-up ("Which image number was the
triangle, and what colour was it?") was answered correctly from the conversation, with
`images_sent` empty: the images were not sent again.

F3's live check, the same day on the same provider, with Images on for the chat: a dataset
of five drawn shapes, and "Look at a few images from this dataset with view_images and tell
me, for each image number, the colour and shape you see." The model first asked for
`limit: 5`, past the schema's maximum; the error said so, and it called again with 4 and
named all four correctly by number (the reply took 3.6 s). The follow-up, "Which of those
image numbers were triangles?", was answered correctly from the conversation with no tool
call and no images sent.

F4's live check, the same day on the same provider, driven by Playwright on a throwaway
instance: two drawn shapes selected in the gallery and dragged onto the chat beside showed
the "Ask the analyst" chip, attached as `[2, 1]`, and the reply named each by number
correctly ("[[image:2]]: A red circle", "[[image:1]]: A blue triangle"). **A script that
sends straight after a drop must wait about 50 ms**: for that long after a drag dnd-kit
swallows clicks (a capture-phase `click` listener on the document) and clears the text
selection, which can drop the composer's caret, so an instant click or Enter does nothing.
No person types that fast; the first attempts of this check did. The local models' image
results are [trial-runs-m12.md](trial-runs-m12.md) § Batch F, images.

## Tests

Attachments: `backend/tests/test_chat_attachments.py` (numbers and refs, the request's
parts and size, sent once, each shut gate, refusals, the preview's peeked numbers and
dropped ids, a failed reply leaving images pending, the 8 cap across messages, a file that
cannot be read, never-shown images named so later, the request-size count, Images off
withholding the reply). `view_images`: `test_analyst_tools.py` (the offer, each scope,
paging, the allowance, the filter's handling of `ImageItem`, and the sentinel test under
every toggle with Images on), `backend/tests/test_chat_view_images.py` (the user message
after the results, the stored numbers and manifest, per-reply caps and images kept for later
rounds, a file that cannot be read, each shut gate, the history rule, the "look again"
line, ordered browsing), and `backend/tests/test_chat_tools.py` (window fitting with per-model measured
`image_tokens` including non-default chat models, capped upfront `view_images` reserve,
size-adjusted small attached images, >8-image / heavy-image tool-text trimming, small-window
`TOOL_TURN_MIN_CHARS` floor on modest overshoot, and Round 2+ upward-only real `tokens_in`
safety net). The e2e journeys are `frontend/e2e/chat-attach.spec.ts` and
`frontend/e2e/chat-view-images.spec.ts`.
