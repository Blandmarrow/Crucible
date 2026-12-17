# The chat stream and the context meter (frontend)

**Status: living.**

How a chat reply's stream is kept alive outside React, and the meter that shows how full the
model's context is. `chatStore` owns each reply's fetch, so a reply survives a pane remount,
a pane move, a dataset switch and leaving the page: `openReplyStream`, settling, a dropped
connection, resume, Stop and deleting a chat mid-reply, and which chat a page shows.
`ContextMeter` reads the `context` the preview carries. The page, its files and query keys,
routing, open-beside and rendering are in [chat-ui.md](chat-ui.md); the Settings → Analyst tab
and the controls that save as you use them are in [chat-settings.md](chat-settings.md). The
routes and events the stream reads are [chat.md](chat.md) and [sending.md](sending.md).

## The stream lives outside React

`useJobSSE` keeps its `EventSource` inside a `useEffect`, so a remount closes it. A chat
reply must survive a pane remount, a pane move, a dataset switch and leaving the page,
so the fetch lives in `chatStore`:

- **`streams`, by chat id**, is what components render: the text so far, the reply's row
  id once `start` arrives, the user's message until its stored copy is fetched, the phase
  and `stopping`. The `AbortController`s sit in a module-level map beside it, since they
  are not data a component renders. One reply per chat, as the server's 409 enforces.
- **`openReplyStream`** is `fetch` and a stream reader, since `EventSource` cannot send a
  body. It splits on blank lines (sse-starlette writes CRLF) and skips `:` keep-alive
  comments. A response that is not OK becomes `SendRefused`, its message read by
  `apiErrorDetail` from the JSON body, so a 422's field list reads as an axios error would.
  **It gives up on a stream that sends nothing for 60 s** (`STREAM_IDLE_MS`), keep-alives
  included, and throws, which the caller reads as a dropped connection (below). A socket
  held open by something in between would otherwise leave the composer on "Stop" until a
  reload. The bound leans on sse-starlette's default 15 s ping, which the route does not
  override: a minute is four missed pings, and the server's own limits (`FIRST_TOKEN_S`,
  `IDLE_S` in [sending.md](sending.md)) end a reply with an event, never with silence.
- **`sendMessage` resolves as soon as the request's fate is known**: true once the server
  accepted it and the stream opened, false on a refusal or no connection, when nothing was
  stored. The composer clears the draft on true and keeps it on false. The rest of the
  stream is read in the background.
- **Settling waits for the stored copy.** When the stream ends, however it ends, the chat
  and the list are invalidated and refetched first, and only then is the stream entry
  dropped. In the other order the reply would blink out between the two copies. Send stays
  off until the entry is gone, since the server would refuse a send that early. A run drops
  only its own entry (`drop` checks the run's `AbortController`), never a later run's.
- **A dropped connection is not a failed reply.** The server's task keeps writing, so the
  toast says to reopen the chat, and the refetch shows what was stored. The reply's id leaves
  `resumed` (below), so reopening does resume it, even when the dropped stream was itself a
  resume.
- **Resume.** Opening a chat whose last message is an assistant row still `partial` calls
  `resumeReply`, which reads `GET …/messages/{id}/stream`. It runs once per reply per page
  load (`resumed`): a row left `partial` with no run behind it, before the startup sweep has
  seen it, would otherwise resume, refetch as `partial` and resume again, forever.
- **Stop** posts the cancel route and lets the stream end with its `done` event. It is off
  until `start` has given the reply a row id. **Deleting a chat** first calls
  `forgetStream`, which aborts the fetch, so the server's own end of the stream is not
  reported as a lost connection. An aborted run skips the settle's refetch, and the chat
  joins `forgotten`, which `resumeReply` refuses: the server stops the reply before it
  deletes, so a refetch mid-delete can still show it `partial`, and a resume would 404 once
  the delete commits. A failed delete takes the chat back out
  (`unforgetStream(qc, datasetId, chatId)`), refetches it, and resumes a reply that is still
  `partial`: `forgetStream` had already dropped the stream, so the reply stayed hidden until
  a reload. It resumes only when that refetch succeeded, since a failed one leaves the old
  copy cached and the chat may be gone. A delete that succeeds takes the chat out of the cached list before its own
  queries are removed, so the view unmounts first; left mounted, its detail and preview
  queries refetched the deleted chat and got 404s.
- **Which chat a page shows** (`useOpenChat` in `ChatPage`) is the pane's own in split view,
  `PaneView.chatId`, so two panes on one dataset can show two chats, and a pinned chat
  comes back with the saved layout. Outside split view it is `openChat`, kept in memory
  by dataset, with no storage key. Either falls back to the newest chat when the one it
  names is gone.

`MessageList.mergeRows` lays the stream over the stored messages: the stream's text wins for
its own row while it runs, and its user message shows until a stored message with the same
id arrives. The list follows the reply while the reader is at the bottom and leaves them
alone once they scroll up. The chat list reads only which chats are writing, as one string,
so a streamed piece re-renders the messages and not the list.

## The context meter

`ContextMeter` sits under the message box, fed by the preview's `context`
([chat.md](chat.md) § Routes), so it moves with the debounced draft like the budget line.
A thin bar holds the request in a solid segment and the room kept for the reply in a faint
one, coloured by `state`: the accent for `ok`, `--warn` for `tight` ("the reply may be cut
off"), `--bad` for `over`. Its line is `aria-live="polite"`, not an alert: it changes on
every settled keystroke, and an alert would be read out each time. With no window it is text
alone: where to type a size, or, for `not_loaded`, that the model isn't loaded. Its tooltip
names the source, says the estimate is approximate, and gives `tool_reserve` when tools are
offered. The Settings readout is debounced on the model name (600 ms). **It never disables Send**, unlike an over-budget send:
the user's ruling of 2026-12-08. While it shows, the budget line drops its own token count,
which the meter already gives. Settings → LLM Providers → **Context size** (0 detects) shows
the saved provider's reading beside the field, from `GET /providers/{id}/context-window`, and
a provider update invalidates `["chat-preview"]` and `["provider-context-window"]`.

## Tests

`frontend/e2e/chat.spec.ts`, against the fake LLM: a reply streams in, gets its strip and
names the chat; the request went out as a stream; a `[[fake:stall]]` reply is stopped with its
text kept; another is picked back up after a reload and then stopped; "What gets sent" turns
captions off for the chat and back. Not covered: rendering safety (no fake preset replies
with markdown images or HTML), a refused send keeping its draft, and a delete mid-reply.
The idle timer has
no test: it needs a minute of silence or a fake clock.

`frontend/e2e/chat-context.spec.ts`: the meter starts `unknown` against the fake, a Context
size typed in Settings (in a second tab, so the chat keeps its place) makes it `tight`, a
long draft makes it `over` with Send still on, and `[[fake:context-full]]` and
`[[fake:overflow]]` end with the context named. The full-context send goes first: a failed
reply leaves the history, which then joins the user messages around it, and the fake would
read the earlier marker again. The server-reported sizes are pytest's
(`test_context_window.py`).
