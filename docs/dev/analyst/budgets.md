# Budgets and the shared provider limit

Token budgets for billed analyst sends (in-flight holds and usage surviving provider
deletion) and the per-provider concurrency limiter shared with caption jobs. The send path
that checks budgets and takes a slot is [sending.md](sending.md), the `llm_usage` table and
settings are [chat.md](chat.md), mid-turn budget stops between tool rounds are
[tool-loop.md](tool-loop.md), the captioning side of the shared limit is
[../captioning/execution.md](../captioning/execution.md), and the family hub is
[../analyst.md](../analyst.md).

## Where things live

- `backend/services/chat_runner/`: `budget_status`, `billed_used`, `billed_used_for_plan`,
  `record_llm_usage`, and `live_provider_id` (`budgets.py`), plus `_hold` / `held`
  (`state.py`).
- `backend/services/llm_limiter.py`: the 2-tier priority limit (`slot`, `interactive_turn`,
  `drain`, `resize`, `sync_provider`, `forget_provider`, `in_use`, `waiting`, `SlotSkipped`)
  shared across analyst chat, plan wakeups (`plan_job`), UI probes, captioning, caption check,
  Look For, attribute batch tagging (`attribute_tag`), visual audits (`visual_audit`), and
  ComfyUI prompt generation.

## Budgets

`chat_runner.budget_status` sums `llm_usage` rows; it keeps no counter. **For chat and
daily budgets, only billed usage counts and only a billed provider is refused** (an
explicit per-plan `max_tokens_budget` also enforces on a free provider, below). Billed
means `provider_is_billed` at call time, recorded on the row. For each send the chat's
billed total and today's billed total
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
limit:** a caption check, look-for, attribute batch tagger, visual audit, or plan wakeup on
the same billed provider is not held. Each records its calls as they end, so only calls in
flight are unseen (unlike caption check and Look For, the attribute batch tagger, visual
audit, and plan wakeups check `analyst_daily_budget_tokens` and pause or fall back once
reached).

**Plan-and-Run isolation (`source="plan_job"`).** Plan-owned `attribute_tag` and
`visual_audit` jobs plus plan wakeups (`chat_runner.run_plan_wakeup`) write
`LlmUsage(source="plan_job", plan_id=plan.id)`. Because `billed_used(db, chat_id=...)`
filters `source == "chat"`, a large plan never exhausts interactive `analyst_chat_budget_tokens`,
while `billed_used(db)` (no `chat_id`) still enforces `analyst_daily_budget_tokens` across
all billed sources and `billed_used_for_plan(db, plan_id, include_free=...)` enforces
`AnalystPlan.max_tokens_budget` (defaulting to `ThresholdSettings.analyst_plan_budget_tokens`
on billed providers).

**A usage row outlives its provider** (`live_provider_id`). `llm_usage.provider_id` is an
enforced foreign key, so a provider deleted while its call ran failed the insert: the call
was billed and no row recorded it, and the chat stored a reply that had arrived whole as
"could not save this reply". The row now goes in with no provider, and still counts, since
`billed` is on the row. The probes and the yes/no calls (`probe_round.py`,
`yes_no_call.py`) write theirs the same way.

## One limit per provider/server, 2-tier priority and KV-cache grace

A provider's `max_concurrent` is how many requests its server takes at once. By the user's
ruling of 2026-11-18 and M13 Phase 2, every OpenAI-compatible request holds one slot of
`llm_limiter.slot(...)` while in flight: Analyst chat, UI probes (`tool_probe`,
`vision_probe`, `logprobs_probe`), captioning (`/captioning/run`, `/captioning/pipeline`),
caption check, Look For, attribute batch tagging (`attribute_tagger.py`), visual audits
(`visual_audit_service.py`), plan wakeups (`chat_runner.run_plan_wakeup`), and ComfyUI
prompt generation (`prompt_generator`: one-shot
`generate_prompts`, background `generate_prompts_job`, `generate_outline`, and
`RewriteSession`). A job's `InOrderCalls` bound is unchanged and still sets its own window
(`docs/dev/captioning/execution.md` § Requests in flight).

- **Two priority tiers (`INTERACTIVE = 0` over `BACKGROUND = 1`).** Interactive calls
  (Analyst chat, UI probes, one-shot `/comfy/generate-prompts`) always wake ahead of queued
  background work (captioning, caption check, Look For, attribute batch tagging, visual
  audits, plan wakeups, background prompt/outline/rewrite jobs); FIFO within each tier. A
  waiter cancelled while queued leaves without a slot.
- **Local `server_root` keying.** Local providers (`not _is_remote(base_url)`) pointing at
  the same host+port share one limit (`local:<server_root>`). While multiple provider rows
  contend on that server at once, the effective cap is `min(max_concurrent)` across
  currently active/waiting rows; when only one row is active, it runs at its own configured
  bound. Remote APIs remain keyed by `provider_id`. `routers/providers.py` calls
  `sync_provider` on create/update (handling URL changes) and `forget_provider` on delete;
  a caller's stale `size` (e.g., an already-started job carrying the pre-edit
  `max_concurrent`) never overwrites a resized limit in place — only `resize` /
  `sync_provider` updates a known provider's cap.
- **KV-cache grace window (`interactive_turn`, `grace_s = 2.0`).** `chat_runner._execute`
  wraps its tool loop in `llm_limiter.interactive_turn(...)`. Releasing an `INTERACTIVE`
  slot opens a 2 s grace window that holds `BACKGROUND` waiters back while local tool calls
  run (~50–500 ms), preventing background scans from stealing the single local server slot
  and evicting a 15k–30k token prompt cache. `INTERACTIVE` waiters are never delayed, and
  exiting the turn (or cancellation) cancels the grace timer immediately.
- **Wait feedback (`on_wait`, `wait_notify_s = 0.5`).** `chat_runner._execute` emits a
  `waiting_for_slot` SSE event if a reply waits past 500 ms for a slot so the UI shows
  `"Waiting for another LLM request to finish…"` instead of appearing stuck.
- **A job Stop drops requests still waiting for a slot.** Background jobs pass their cancel
  flag as `stop`. A request still queued when Stop comes raises `SlotSkipped` and is never
  sent, and captioning / caption check / Look For / prompt generation / blueprint rewrite
  loops all treat it as a clean cancellation (`stop_skipped` / `stop_reason = "cancelled"`).
  Each caption loop records `stop_skipped` because when *every* remaining request was
  already queued behind a chat and dropped by Stop, `InOrderCalls.stopped` is never set
  (the window had already submitted them); checking `stop_skipped` ensures the job still
  ends `cancelled` rather than `completed`.
- **Not covered:** Ollama, which has no provider row and keeps its own per-job bound.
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
  requests still queued, one with every request already waiting still ending `cancelled`,
  `waiting_for_slot` SSE emission after `DEFAULT_WAIT_NOTIFY_S`, and HTTP 409 refusal when
  local Strata is unloaded for an active exclusive GPU job.

`backend/tests/test_llm_limiter.py` covers the limiter on its own: FIFO order, 2-tier
priority (`INTERACTIVE` ahead of `BACKGROUND`), local `server_root` sharing and active
`min` concurrency, `interactive_turn` KV-cache grace (protection, expiry, cancellation
cleanup), `on_wait` callback, `prompt_generator.RewriteSession` integration, resize in
place, a waiter giving up on `stop`, and a fresh limit per event loop.
