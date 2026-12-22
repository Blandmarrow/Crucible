# Budgets and the shared provider limit

Token budgets for billed analyst sends (in-flight holds and usage surviving provider
deletion) and the per-provider concurrency limiter shared with caption jobs. The send path
that checks budgets and takes a slot is [sending.md](sending.md), the `llm_usage` table and
settings are [chat.md](chat.md), mid-turn budget stops between tool rounds are
[tool-loop.md](tool-loop.md), the captioning side of the shared limit is
[../captioning/jobs.md](../captioning/jobs.md), and the family hub is
[../analyst.md](../analyst.md).

## Where things live

- `backend/services/chat_runner.py`: `budget_status`, `_hold` / `held`, and
  `live_provider_id`.
- `backend/services/llm_limiter.py`: the per-provider limit (`slot`, `resize`,
  `SlotSkipped`) shared with captioning.

## Budgets

`chat_runner.budget_status` sums `llm_usage` rows; it keeps no counter. **Only billed usage
counts, and only a billed provider is refused.** Billed means `provider_is_billed` at call
time, recorded on the row. For each send the chat's billed total and today's billed total
(`local_day`, the machine's calendar date) are compared with the two settings. The
comparison uses the most the send could use: the context's estimate plus the provider's
`max_tokens` for the reply. A send that would pass either budget is a 409 whose message names
both numbers and where to raise them. `POST /chats/{id}/preview-context` returns the same
figures as `budget`, so the composer can warn before Send.

**A send in flight holds its estimate against the day** (`_hold`, `held`). A reply records
its usage only when its call ends, so the rows say nothing of it until then: two chats on
one billed provider, sent together, each passed the daily check on the same room, and the
day ended at 3,136 tokens against a budget of 2,623 (the final review of 2026-12-16). The
hold is taken before the check with no await between, so of two sends at once the second
sees the first's however their checks interleave; it is released by the run's task ending,
after its usage is recorded, or at once when the send is refused. `budget_status` adds the
other sends' holds to the day's total (`BudgetOut.day_held`, named in the 409), and so does
`_budget_stop` between tool rounds. It is in memory only, since a restart ends the replies
with it. The chat's own budget needs none: a chat writes one reply at a time. **Known
limit:** a caption check or look-for job on the same billed provider is not held. It
records each call as it ends, so only its calls in flight are unseen.

**A usage row outlives its provider** (`live_provider_id`). `llm_usage.provider_id` is an
enforced foreign key, so a provider deleted while its call ran failed the insert: the call
was billed and no row recorded it, and the chat stored a reply that had arrived whole as
"could not save this reply". The row now goes in with no provider, and still counts, since
`billed` is on the row. The probes and the yes/no calls (`probe_round.py`,
`yes_no_call.py`) write theirs the same way.

## One limit per provider, shared with captioning

A provider's `max_concurrent` is how many requests its server takes at once. By the user's
ruling of 2026-11-18, a request now holds one slot of `llm_limiter.slot(provider_id, ...)`
while it is in flight. That covers the chat's whole stream and each caption request in
`/captioning/run` and `/captioning/pipeline`, so a caption job and the chats on one provider
no longer exceed it together. The job queue runs one job at a time, so two caption jobs never
overlapped anyway. A job's `InOrderCalls` bound is unchanged and still sets its own window
(`docs/dev/captioning/jobs.md` § Requests in flight).

- **One limit per provider and event loop, resized in place.** The `size` a caller passes
  only sizes a limit when it is first made. A changed `max_concurrent` reaches it only
  through `resize`, which the providers route calls after the update. A caption job keeps
  the setting it read at its start, and that stale copy must not split the limit in two.
  A shrink takes effect as slots come back.
- **First come, first served**, and a waiter cancelled while queued leaves without a slot.
- **A caption Stop drops requests still waiting for a slot.** The caption calls pass the
  job's cancel flag as `stop`. A request still queued when Stop comes raises `SlotSkipped`
  and is never sent, and both finish loops skip it without counting a failure. Without
  this, Stop would be followed, minutes later, by requests queued behind a chat. **Each
  loop notes the skip** (`stop_skipped`) and ends the job `cancelled` on it, as
  `caption_check` does. `InOrderCalls.stopped` alone misses the case where every request
  had already started and the last ones were waiting for a slot: the job then ended
  `completed` with those images skipped and uncounted, and an automated run moved on to its
  next stage.
- **Not covered:** Ollama, which has no provider row and keeps its own per-job bound, and
  ComfyUI prompt generation (`prompt_generator`), which builds its own client.
- **Paid-call counting.** A caption request waiting for a slot has already been started as
  far as `InOrderCalls` is concerned. If the job then ends early, `_record_calls_started`
  counts it as sent, and a skipped request still advances `done_items` past it. For an
  automated run's paid-call cap that over-counts, which is the safe direction.

## Tests

`backend/tests/test_chat_send.py`, against `fake_llm`, covers:

- budgets refusing a billed send, counting a failed billed call, leaving a free provider
  alone, a send in flight holding its estimate against the daily budget
  (`test_a_send_in_flight_holds_its_estimate_against_the_daily_budget`), and a provider
  deleted mid-reply keeping its usage and reply
  (`test_a_provider_deleted_mid_reply_keeps_the_usage_and_the_reply`);
- a chat and a caption job queuing on one provider slot, a caption Stop dropping the
  requests still queued, and one with every request already waiting still ending `cancelled`.

`backend/tests/test_llm_limiter.py` covers the limiter on its own: order, resize in place,
a waiter giving up on `stop`, and a fresh limit per event loop.
