# PM-039: A queued action job ran a card nobody confirmed

### Symptom

An analyst action card went from `pending` to `done`, with its score job queued and an
"Analyst action" snapshot taken, though nobody had pressed Confirm on it. The steps: confirm
an action while another job holds the worker, delete that chat while the action's job
waits, then get action cards in a new chat. When the old job reached the worker it ran the
new chat's first card.

When the new card's kind or its pinned detail did not match the old one, the job wrote
`failed` or `stale` on it instead, and the card could no longer be confirmed.

Found by the final review of `feat/analyst` on 2026-12-16, before M12 reached `main`, and
reproduced through the real API with foreign keys on. No user met it.

### Root cause

- **`chat_actions.id` is a plain `INTEGER PRIMARY KEY`, and SQLite reuses the highest freed
  id.** Without `AUTOINCREMENT` the next row gets `max(id) + 1`. Deleting a chat cascades its
  actions away, so the newest ids are free again, and the next reply's actions take them.
- **The job kept only the id.** `_attempt` loaded `ChatAction` by `action_id` and treated
  "row is None" as "the chat was deleted". A row was there: another chat's, `pending`. The
  job never asked whether the row was the one its confirm had claimed, and `_end` wrote the
  outcome by id alone too.

The delete was allowed on purpose: a chat can be deleted while its action's job waits, and
the job is meant to end quietly. The guard for that case was the one id reuse defeats.

### Generalizable rule

**An integer id held across an await, a queue or a restart names a row only until that row
is deleted. Check that the row is still yours, not only that a row is there.**

- In SQLite a plain integer key is reused after a delete. `AUTOINCREMENT` stops that, at
  the cost of a table rebuild, and most tables here do not have it. String UUID keys
  (`images`, `chats`, `background_jobs`) are not reused.
- A job, a retry or a stored reference that outlives its row needs a second fact that only
  the right row has: the claimed status and the job's own id here; the owner's id elsewhere.
- "Is None" is the wrong test for "was deleted" on such a table. So is "exists".
- Put the check in the writes as well as the read. A conditional `UPDATE` keyed on the id
  alone writes on whichever row has it now.

### Why it wasn't caught the first time

- **The test for the deleted chat ended there.** `test_deleting_the_chat_while_the_job_waits_is_harmless`
  deleted the chat and released the worker with no new row in the table, so the id stayed
  free and the "row is None" guard held.
- **The hazard was known, in one place.** `analyst_context._look_for_lines` says that
  `chat_action_id` "outlives a deleted chat, and SQLite reuses the highest ids" (the G2c
  review). It was fixed where it was found and not searched for elsewhere.
- **Every review read the job against one chat.** Phase 4's reviews, the branch review of
  2026-12-09 and its six fixes all checked confirm, cancel and delete on the same chat.
  The fault needs a second chat.

### Fix

The final review's fixes PR (2026-12-16):

- `analyst_actions._is_this_jobs(action_id, job_id)`: the id with `job_id` this job's.
  `_attempt` returns as for a deleted chat unless the row is `running` and carries this
  job's id; the two conditional `UPDATE`s inside `busy` and `_end` match on the pair.
- `test_a_waiting_job_never_runs_the_card_that_took_its_deleted_actions_id` asserts the
  premise (the new card has the old id), that the card stays `pending` with no job run, and
  that it can then be confirmed and run as its own.
- Record: `docs/dev/analyst/action-job.md` § The job.

Not done: `chat_actions` was not rebuilt with `AUTOINCREMENT`. The check is the fix, and a
rebuild would still leave every other integer-keyed table as it is.

### Status & date

MITIGATED, fixed 2026-12-16. The job's reads and writes are keyed on the row its confirm
claimed, and a test holds the reused id. The class stays live for any integer id kept
across a queue or a delete: `look_for_runs.chat_action_id` is guarded by its reader, and a
new reference of this kind needs the same.
Last reviewed for staleness: 2026-12-16.
