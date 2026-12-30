# What a chat request costs to resend

**Status: living.** A model keeps nothing between two calls, so every send carries the
system prompt, the context and the history again, and a reply that uses tools sends them up
to five times. This file covers the three things that keep that cheap (the user's call of
2026-12-17, [decision 21's amendment](../decisions/21-dataset-analyst-followups.md)): the
cached input Crucible records, the history cut in steps, and the order of the context. The
context itself is [chat.md](chat.md); the send and its usage rows are
[sending.md](sending.md); the budgets are [budgets.md](budgets.md); the family hub is
[../analyst.md](../analyst.md).

## Where things live

- `backend/ml/chat_stream.py`: `cached_tokens`, and `StreamResult.tokens_cached`.
- `backend/services/chat_runner/`: `_Run.tokens_cached` and `add_cached` (`state.py`),
  written by `_record_round` (`budgets.py`) and `_finish` (`persistence.py`).
- `backend/models/chat.py`: `LlmUsage.tokens_cached` and `ChatMessage.tokens_cached`
  (migration `d9a3c5e7b1f4`).
- `backend/services/analyst_context/`: `HISTORY_STEP_SHARE` (`contracts.py`), `_step_start`
  and the `step` of `_history` (`history.py`), and the section order in `build_context`
  (`_Parts.tail` in `builder.py`).
- `frontend/src/components/chat/MessageList.tsx`: the reply's token line (`Ending`).

## What a prompt cache needs

A server can reuse the work of reading a prompt when a new request starts with the same
text as a recent one, and a billed one usually charges less for that part. Two things
follow, and the rest of this file is built on them:

- **Only the start counts.** The match runs from the first character to the first one that
  differs. Whatever changes early costs everything after it.
- **The request must grow at its end.** A turn's tool rounds already do: each repeats the
  one before and adds to it. From one turn to the next, the history is what has to hold
  still.

## Cached input is recorded

`cached_tokens(usage)` reads how many of the prompt's tokens the server took from its cache:
OpenAI's `prompt_tokens_details.cached_tokens`, which most gateways and local servers copy,
or DeepSeek's `prompt_cache_hit_tokens`. It is held to 0..`prompt_tokens`.

- **None is "not reported", never 0.** A server with no cache and one that does not say look
  alike otherwise, and a 0 would read as a measured miss. The columns are nullable for that.
- **One number per call, a sum per reply.** Each `llm_usage` row has its call's
  `tokens_cached`; the reply's is the sum over the calls that reported one, NULL when none
  did. The `usage` event carries the running `tokens_cached` beside its three other keys.
- **It is shown, never subtracted.** The cached part is inside `tokens_in`, and a budget
  still counts `tokens_in` in full: providers discount cached input at different rates, and
  a budget that guessed the rate could let a chat past its limit. So a budget can overstate
  the money spent, never understate it.
- **Only the chat records it.** The probes and the yes/no calls leave the column NULL.

The reply's token line reads `1,234 in (900 cached) · 56 out` when the number is there, and
as before when it is not.

## History in steps

Before this, `_history` kept the newest messages that fit, so once a chat passed its
budget, every send dropped its oldest message. The history then never started on the same
message twice, and nothing behind the system message could match.

Now what does not fit is dropped a block at a time. Blocks of `HISTORY_STEP_SHARE` (a third)
of the history budget are counted over the messages' **stored** text from the chat's first
message. The kept history starts at the first block that opens at or after the oldest
message that fits (`_step_start`). It keeps that start send after send, then moves a whole
block.

- **Stored text, not sent text.** A withheld reply and an attachment's line change what is
  sent, not what is stored, so a privacy toggle moves no block.
- **The floor wins.** A start that would leave fewer than `HISTORY_FLOOR_MESSAGES` is not
  taken, and when no block opens in time (messages larger than the budget) the history is
  the oldest that fits, as before. The floor is counted from the first user turn at or
  after the block's opening, since a history never opens on a reply; counted before that,
  a block opening on a reply left one message too few (the review of 2026-12-17).
- **The preview agrees with the send.** The step comes from the whole budget
  (`sizing.history_chars`), not from what the draft leaves of it.
- **The price** is history between about two thirds and all of the budget, where it was
  always nearly all. The manifest's `history_dropped` counts the block's messages too.
- **The step is sized without a send's attached images.** They take room from a
  window-sized budget on the one send that carries them, and a step that shrank with it
  moved every block on that send and back on the next (the same review).
- **A budget that really changes moves the blocks**: a different window, the billed
  setting, or a system message of another length. The last changed the request's start
  anyway.

## The order of the context

The sections go from the steadiest to the one that changes most: the name and goal, the
notes, then the counts and findings, then the data block. A caption job changes the counts
and leaves the notes alone, so the notes sit ahead of them. "Since your last reply" is last
of all (`_Parts.tail`): it is there on the send after a change and gone on the next, and
anywhere earlier it moved everything behind it both times. With it last, the send without it
is the exact start of the send with it.

## What was not done

- **The context after the history.** It would cache better, but the trials tuned the prompt
  with the context in the system message, and a strict chat template takes one system
  message, first.
- **A summary of old history**, written by an extra call: it costs a call and loses detail.
- **Conversations stored by the provider**: the model still reads all of it on each turn.
- **Anthropic's cache marks.** Its cache needs marks in the request, which a plain
  OpenAI-compatible request has no field for.

## The live check (2026-12-17)

Six short requests built from Crucible's own prompt and tool schemas, with made-up counts,
sent through `stream_chat` to two providers of the dev install:

| Request | Strata, Qwen 3.8 Flash: cached of input | First text |
|---|---|---|
| A first send | 0 of 1,514 | 1.6 s |
| The same again | 1,509 of 1,514 | 0.2 s |
| The same system, twelve history messages | 0 of 3,158 | 1.3 s |
| That history slid by one exchange | 0 of 2,884 | 1.4 s |
| The same start, two messages added | 3,153 of 3,189 | 0.4 s |
| One count changed in the context | 0 of 3,158 | 1.3 s |

- **Strata reports the number, and matches a whole earlier request or nothing.** A request
  that adds to an earlier one is nearly all cached. One that shares only its system message
  with it is not cached at all, and neither is a slid history. So on Strata the step is the
  change that counts, the order of the context does nothing, and what it buys a local model
  is time before the first token.
- **Gemini 2.5 Flash's OpenAI-compatible endpoint reports nothing**: `prompt_tokens_details`
  came back null on two identical requests of 2,393 tokens. Crucible cannot tell whether
  that endpoint caches, and the token line shows no cached part for it.
- **No billed provider that reports the number was tried.** Whether a long chat's sends hit
  one's cache is therefore reasoned from how such caches work, not measured.

## Tests

- `test_chat_send.py`: `cached_tokens` on both spellings, None against 0, the bounds; a
  reply's cached input on the usage row, the event and the message.
- `test_chat_tools.py`: the sum over a turn's rounds, and a round that reports none.
- `test_fake_llm.py`: the fake's `cached_tokens`, read through the real client.
  `[[fake:cached]]` scripts it for a browser spec, and `frontend/e2e/chat.spec.ts` reads
  the token line.
- `test_analyst_context.py`: the history's start holding and then moving a block, the floor,
  a block that opens on a reply, a withheld reply moving no block, the preview cutting as
  the send does; the context's order, and the send without "Since your last reply" being
  the start of the one with it.
- `test_chat_attachments.py`: an attached image leaving the step as it was.
