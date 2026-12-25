# Images in the chat

**Status: living.** M12 follow-up batch F; rulings in decision 21's batch F amendment
(`docs/dev/decisions/21-dataset-analyst-followups.md`). How the analyst chat comes to send
images: the gates an image must pass, the per-model vision check, and the payload that
carries the pixels. F1 built these; F2 sends the images a user attaches to a message;
F3's `view_images` lets the model ask to see images itself. The Images category's place among the others is in
[chat.md](chat.md) § Privacy: three layers; the probe rules the vision check copies are in
[tools.md](tools.md) § The probe.

## Where things live

- `backend/services/analyst_images.py`: `image_gate`, `encode_for_chat`, `image_part`,
  `IMAGE_TOKENS`.
- `backend/services/vision_probe.py`, `POST /providers/{id}/probe-vision`,
  `openai_providers.vision_probe` (migration `b7d3f9a1c5e8`), and
  `schemas.openai_provider.vision_verdict` and `vision_entries`.
- `backend/services/probe_round.py`: the streamed round the tool probe and the vision
  check share.
- `ImagesOut` on `POST /chats/{id}/preview-context` (`backend/schemas/chat.py`).
- Attachments: `ChatMessage.attachments` (migration `c2e8a4f6d1b3`), `image_ids` on
  `SendRequest` and `PreviewRequest`, `TextPart`/`ImagePart` in `backend/schemas/chat.py`,
  `analyst_context._attachments`, `analyst_images.check_attachable`, `materialize` and
  `request_chars`, `analyst_refs.peek_numbers`; on the page, `chatStore.attached`, the
  composer's chips, `MessageList`'s thumbnails and the **Ask the analyst** entry points.
- `view_images` (F3): `analyst_tools._view_images` and `_sample_page`, `ImageItem` and
  `ToolRender.images` in `analyst_context.py`, `VIEW_PER_CALL` and `VIEW_PER_REPLY` in
  `analyst_images.py`, `chat_runner._run_tools` and `_execute`, `ChatToolCall.images`
  (migration `d4f1a7c3e9b2`); on the page, `ToolCalls.tsx`'s thumbnails.
- The drop (F4): `frontend/src/components/chat/chatDrop.ts`, `chatStore.dropHover`, and the
  chat branch of `GalleryPage`'s drag ([../gallery/drag-drop.md](../gallery/drag-drop.md)
  § Dropping cards onto the analyst chat).
- `frontend/src/components/providers/VisionCheck.tsx`, on `ProbeCheck.tsx` with
  `ToolCheck` and `LogprobsCheck`, and `OtherModelsChecked.tsx` with `probeVerdicts.ts`
  (§ The vision check); the Images line in `frontend/src/components/chat/ContextDialog.tsx`.

## The gates

`image_gate(provider, model, privacy)` is the one reader of the gates. It returns None
when an image may go, or the first gate that is shut, in the order the user would fix them:

1. `no_provider`: the chat has none.
2. `privacy`: the chat's Images category is off (`effective_privacy`).
3. `send_images`: the provider's switch is off (`provider_sends_images`), the same switch
   the caption check reads ([caption-check.md](caption-check.md) § Which providers may
   receive images).
4. `unchecked` or `failed`: the model has no vision verdict, or failed it
   (`vision_verdict`, which tells the two apart, since one wants a click and the other a
   different model).

The caps of ruling 8 (updated in Decision 25 Step 4) are the last gate: 8 images per
message (`MAX_ATTACHED_IMAGES`, § Attachments), and `Sizing.max_images_per_reply` through
`view_images` in one reply (configurable in Settings → Analyst, `1`–`10,000`, defaulting to
`16` for local/free providers and `8` for billed providers; one call may use all images left,
while omitting `limit` defaults to `min(VIEW_PER_CALL, max_images_per_reply)` = 4 when at
least 4 are allowed). The preview route returns the gate as
`images: {sendable, reason, view_per_call, view_per_reply}` (both set to the chat's resolved
`max_images_per_reply`), and "What gets sent" shows it under the Images box, with a
**Check vision** button when the reason is `unchecked` or `failed`; it states `view_images`'
per-reply cap from `view_per_reply` rather than keeping a copy.

**The Images category follows the other categories' rules**: off for a billed provider and
on for a free one when nothing is saved. Until batch F it was reserved, and the UI left
it out of every set it saved, so **a set saved before F follows Captions**
(`LATER_CATEGORIES`): a set narrowed to numbers only must not switch Images on. An image
says as much about a dataset as a caption does, which is why Captions is its kin. **It
narrows and never widens** (`NARROW_ONLY`): a set without Images gives it Captions' value
only where the layer beneath had it on, so a chat's set from before F cannot turn Images
on over the provider's own "Images off", nor a billed provider's old set over its default
(the F1 review; Sources and Prompts keep the plain rule). The
category says whether the user allows images; whether an image can go at all is the
gate's question, so the box can be on while the line under it says why nothing would go.

**History.** A reply whose manifest says it sent images is withheld once Images is off, by
the rule that withholds a reply for any category ([chat-history.md](chat-history.md) § History). A reply
with no manifest counts as having seen every category but images, since no reply before
batch F could see them. A reply's manifest records `images.sent` as true only when its send
carried pixels (§ Attachments).

## The vision check

`vision_probe.probe` draws a 256×256 white image with one shape in the box
(64,64)–(192,192): a colour from red, green and blue and a shape from circle, square and
triangle, picked at random (`_pick`). It asks the model to name both in two words. Nine
combinations, so a model that cannot see passes by guessing one time in nine. A logprobs
pass does not count: a model that cannot see can still answer "yes". A third word, the
background's colour, was tried and dropped on 2026-12-12: the model it was meant to fail
sees colours fine wherever an image has contrast ([trial-runs-m12.md](trial-runs-m12.md)
§ Batch F, images).

- **The chat's request shape.** One user turn whose content is the image part, then the
  question (the order the logprobs probe proved on local servers), sent through
  `probe_round.round_trip`, the streamed path the chat uses. No tools, no system message,
  no temperature, the provider's Max tokens.
- **Thinking written inline is cut first** (`yes_no_logprobs.answer_after_thinking`, the
  caption check's cut): only the text past the last `</think>` or channel marker is read,
  and a reply still thinking when Max tokens ran out is the 502 case, not a wrong answer.
- **The read** (`read_answer`): the drawn colour and no other of the three, and a word for
  the drawn shape and none for another. A shape's words are lenient ("disc", "oval",
  "rectangle"), since a model fails only by naming the wrong one or two.
- **Stored**: a pass, a wrong or empty answer, and a `rejected` 4xx, often a server saying
  the model takes no images; the detail carries its scrubbed message. **Not stored** (502):
  any other failure, a reply cut off at Max tokens before it answered, or `PROBE_TOTAL_S`
  (300 s).
- **Refused (409)** when Send images is off, while a check of the same model runs (the
  `_probing` guard, taken before the first await), and for a billed provider when today's
  budget could not cover one call: `IMAGE_TOKENS`, the prompt and a full reply.
- **Stored only against the server checked**: the base URL, whether it bills and the
  switch are compared before the write, and PATCH clears `vision_probe` with the other
  verdicts on a new address or a change in billing.
- **Shown per model**: Settings → LLM Providers runs `VisionCheck` for the default model
  only, and `OtherModelsChecked` (`frontend/src/components/providers/`) lists every other
  model in `vision_probe` under it. Without that line, a chat's check on its own model was
  saved but looked lost from Settings. The badge words live in `probeVerdicts.ts`, shared
  by the check and the line; the logprobs and tools checks use the same pair.

`probe_round.py` is the tool probe's former `_round` and `_record_usage`, moved so the
two probes share one path: a slot of the provider's limit, `make_client`, the chat's two
time limits, and a usage row with no chat under the rule a reply follows.

The fake LLM answers the check by looking (`_vision_answer` in `backend/tests/fake_llm.py`):
the centre pixel gives the colour and the box's corners the shape, so e2e sees a real pass.

## The payload

`encode_for_chat(row, provider)` proves the stored path inside the datasets folder with
`utils.contained_path` before it reads a byte, since the bytes leave the machine, and
returns None for a path outside it. `encode_data_url` then runs on the default pool (CPU
work, never the GPU thread): `open_rgb` applies EXIF orientation, the image is shrunk to
the provider's `max_image_px` on its long side (never enlarged) and re-encoded as a JPEG
that carries no metadata, so no EXIF or GPS block goes with it. `image_part` wraps the URL
as a content part. Pixels go out only through `build_context` and `render_tool_result`,
the analyst's first invariant (`docs/dev/analyst.md` § Invariants); a text tool item may not carry the Images category.

A file that cannot be read raises as `open_rgb` does; a caller sending several images
catches it per image, so one bad file does not fail the turn.

`IMAGE_TOKENS` (1,000, the caption check's figure) is what one image counts for in the
context meter and a billed budget's pre-check; the server's usage still decides the budget.

## Attachments

F2; rulings 3, 4, 5, 8, 10 and 11. The user attaches up to `MAX_ATTACHED_IMAGES` (8) images
of the chat's dataset to a message; the model sees their pixels with that message only.

- **Stored as numbers.** The send checks every id is an image of the chat's dataset
  (`check_attachable`, 422 otherwise, and past 8), numbers them with
  `analyst_refs.number_images` and stores the numbers on the user row in the same commit,
  so the reply's build finds them. Numbers, not ids, with no foreign key, as `chat_refs`
  (ruling 4): a model cites `[[image:N]]` and the label actions can name them.
- **Pending, and sent once.** `analyst_context._attachments` calls the images on user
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
  chars); `estimated_tokens` adds `IMAGE_TOKENS` per image, and sizing reserves the same
  before it sizes the history. Every request-size estimate goes through
  `chat_runner._request_chars`, which counts an image as `IMAGE_CHARS` through
  `analyst_images.request_chars`: its base64 would read as tens of thousands of tokens to
  the budget check between rounds.
- **The preview.** `PreviewRequest.image_ids` shows a draft's images before the send, under
  the numbers a send would give (`peek_numbers`, which writes nothing), even before any
  text is typed. "What gets sent" draws an image part as its thumbnail. An attached id no
  longer in the dataset (deleted or moved since) is a 422 on the send, but the preview
  leaves it out and names it in `dropped_images`, and the page takes it out of the draft
  with a notice, rather than every send failing on it.
- **The page.** `chatStore.attached` holds the images waiting for a dataset's next
  message (not one chat's), deduped and capped at 8, not persisted; an accepted send takes
  out the images it carried, and only those. **Ask the analyst**, on the gallery's selection bar (`ask-analyst`, shown by
  default, so `hydrateSelectionBar` appends it to a saved bar too) and on the image detail
  page, adds to it and opens the chat beside through `useOpenChatBeside`, which focuses a
  chat pane already on that dataset. The bar's button is disabled past 8, across datasets,
  or when none of the selection is in this pane's dataset. **Dragging gallery cards onto
  a chat pane beside** (F4) adds to it too, with the drag's selection rule; a chat on
  another dataset refuses the drop (ruling 5). It needs no shared drag context: the chat
  pane marks itself as a zone and the gallery's drag hit-tests the pointer
  ([../gallery/drag-drop.md](../gallery/drag-drop.md) § Dropping cards onto the analyst chat). The composer shows the chips, "N / 8" and, when the gate is shut, "Sent as
  numbers only"; a sent message shows its attachments as image chips.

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
  messages, one user message holds "The images from view_images, as its result said:"
  and each image after its `[[image:N]]`. It stays in the request for the reply's later
  rounds (the user's choice: the model keeps sight of them while it works), and
  `_request_chars` counts each as `IMAGE_CHARS`, so the budget check between rounds sees
  them. **Room is kept for them**: with the tool offered, sizing reserves
  `min(max_images_per_reply, VIEW_RESERVE_MAX_IMAGES)` (at most 8) images' worth before it
  sizes history and tool text, so a small window does not overflow right after the model
  looks (the F3 review) while high user-configured image limits never starve chat history
  (Decision 25 Step 4). History never carries tool results, so they leave with the reply
  (ruling 10).
- **The caps.** One call may ask for up to `max_images_per_reply` (sized per send in
  `analyst_tools.tool_specs(..., max_images=...)` without mutating `TOOLS`, and validated by
  `ViewImagesArgs` via Pydantic validation context; omitting `limit` defaults to
  `min(VIEW_PER_CALL, max_images_per_reply)`). `_execute` counts the images a
  reply was sent and passes the rest of `sizing.max_images_per_reply` into `_run_tools`,
  where each call checks `images_fitting_window` against the prompt grown by earlier calls
  in the same round (`ToolCtx.images_left`, [tool-loop.md](tool-loop.md) § One turn, several
  calls). That check reserves `min(max_tokens, 4_000)` (`IMAGE_WINDOW_OUTPUT_RESERVE_MAX`)
  inside 85% of the window, so a high Max tokens set for reasoning models does not starve
  image room on 32k contexts. Once a reply has viewed more than the 8 upfront-reserved images
  on a known window, `effective_tool_turn_chars` also holds remaining tool-result text to
  what the window leaves (updating after each call in a round alongside image room) so extra
  images and text lookups share the remaining window cleanly. A sample page larger than what
  is left shows its first images and says so; a
  call with none left is an error asking the model to answer from what it saw (and naming
  context size, Max tokens, or starting a new chat when the window capped it). Both name the
  window instead when that is what lowered the number (`ToolCtx.images_window_capped`).
- **The page** shows the images as thumbnail chips in the call's details
  ([chat-ui.md](chat-ui.md) § Tool calls), from `ToolCallOut.images`.

## The live check (2026-12-12)

On a throwaway instance with Gemini 2.5 Flash (Send images ticked, since it is remote and
billed), **Check vision** passed in 1.6 s: "Passed: the model named the red square." A chat
on it then read the gate in each state through `preview-context`: Images off by the billed
default (`privacy`), sendable once the chat turned Images on, `send_images` with the
switch off, and `unchecked` for another model on the same provider. A local model was not
checked: the GPU was busy, and an LM Studio run waits for an idle one.

F2's live check, the same day on the same provider: two drawn images attached to one
message (a red circle and a blue triangle, 600×500) were described correctly, each by its
number, with `images_sent` [1, 2]. A paced follow-up ("Which image number was the
triangle, and what colour was it?") was answered correctly from the conversation, with
`images_sent` empty: the images were not sent again.

F3's live check, the same day on the same provider, with Images on for the chat: a dataset
of five drawn shapes, and "Look at a few images from this dataset with view_images and tell
me, for each image number, the colour and shape you see." The model first asked for
`limit: 5`, past the schema's maximum; the error said so, and it called again with 4 and
named all four correctly by number (the reply took 3.6 s). The follow-up, "Which of those
image numbers were triangles?", was answered correctly from the conversation with no tool
call and no images sent. A local model was not checked: that waits for an idle GPU.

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

`backend/tests/test_vision_probe.py` (the fake's reader against all nine drawings, the
read, the route's pass, each stored failure, no verdict, the deadline, the switch, a
double-click, the budget, model choice, the clear on a server change, malformed entries),
`test_analyst_images.py` (each gate and their order; the payload's size, orientation,
stripped metadata and refusal outside the tree), `test_analyst_context.py` (Images changes
no context text in F1, follows Captions in an older set, and withholds only a reply that
saw images) and `test_chats_http.py` (the defaults, the 422 lifted, the preview's gate).
Attachments: `backend/tests/test_chat_attachments.py` (numbers and refs, the request's
parts and size, sent once, each shut gate, refusals, the preview's peeked numbers and
dropped ids, a failed reply leaving images pending, the 8 cap across messages, a file
that cannot be read, never-shown images named so later, the request-size count, Images
off withholding the reply). `view_images`: `test_analyst_tools.py` (the offer, each
scope, paging, the allowance, the filter's handling of `ImageItem`, and the sentinel test
under every toggle with Images on) and `backend/tests/test_chat_view_images.py` (the user
message after the results, the stored numbers and manifest, eight per reply and images
kept for later rounds, a file that cannot be read, each shut gate, the history rule, the
"look again" line). The e2e journeys are `frontend/e2e/chat-images.spec.ts` and
`frontend/e2e/chat-attach.spec.ts`; `view_images`' is `frontend/e2e/chat-view-images.spec.ts`.
